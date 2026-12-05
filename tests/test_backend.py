"""Backend regressions and real stdio/worker integration tests."""
import base64
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
from io import BytesIO
import json
import math
import os
from pathlib import Path
from queue import Queue
import random
import re
import shutil
import statistics
import struct
import subprocess
import sys
import tempfile
from threading import Event, Lock, RLock
import time
from types import SimpleNamespace
import unicodedata
import unittest
from unittest.mock import Mock, patch
import zlib

import pymupdf as fitz
from PIL import Image

from server.annotations import Annotations
from server.checkpoints import Checkpoints, validate_rel_path
from server.compiler import Compiler, aux_hash, bibliography_key
from server.differ import python_diff, tokenize
from server.log_parser import parse_log
from server.layout_guard import alert_delta, analyze_layout
from server.mcp_server import RESOURCE, Studio, _is_excluded_workspace, _uri_or_path_to_dir, data_dir, dispatch, TOOLS
from server.projects import MANIFEST_NAME, ProjectRegistry, find_project_root, read_manifest
from server.superpowers import draft_markers, parse_tex_macros
from server.renderer import Renderer
from server.render_worker import encode
from server.synctex_engine import SyncIndex, _scoped_paragraph_break_tail, locate_text
from server.turbo_bridge import _RELAY, TurboSession, _relay_output, crop_png_band, is_turbo_available
from server.win_proc import Cancelled, run_tool

ROOT = Path(__file__).resolve().parents[1]


class TemporaryCase(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name).resolve()


def serve_render_page(bridge):
    """Answer a mocked TurboSession.render_page from its mocked PNG and text methods."""
    def render_page(page, dpi=144, *, include_text=True, clip_band_bp=None,
                    include_band_text=False, clip_band_raster=True):
        png, elapsed = bridge.render_page_png(page, dpi)
        frame = {"png": png, "dpi": dpi, "band_bp": list(clip_band_bp) if clip_band_bp else None,
                 "band_px": ([math.floor(clip_band_bp[0] * dpi / 72), math.ceil(clip_band_bp[1] * dpi / 72)]
                             if clip_band_bp else None),
                 "page_px": [2, 2],
                 "page_height_bp": 792.0, "render_ms": elapsed}
        if include_text:
            frame.update(lines=bridge.extract_page_text(page)["lines"], text_ms=0.5)
        return frame

    bridge.render_page.side_effect = render_page
    return bridge


def puff_fingerprint(root):
    hashes = {}
    for path in root.rglob("*"):
        if path.is_file() and not path.is_symlink():
            with path.open("rb") as stream:
                hashes[path.relative_to(root)] = hashlib.file_digest(stream, "sha256").digest()
    return hashes


def png_rows(rows, filters=None):
    """Encode 8-bit grayscale rows the way MuPDF does: one filter byte per row, then deflate."""
    def chunk(kind, body):
        return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

    raw = b"".join(bytes([0 if filters is None else filters[y]]) + bytes(row) for y, row in enumerate(rows))
    header = struct.pack(">IIBBBBB", len(rows[0]), len(rows), 8, 0, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw))
            + chunk(b"IEND", b""))


class TurboTests(TemporaryCase):
    def mock_turbo(self, studio, source):
        available = patch("server.mcp_server.is_turbo_available", return_value=True)
        session = patch("server.mcp_server.TurboSession")
        self.addCleanup(available.stop)
        self.addCleanup(session.stop)
        available.start()
        bridge = session.start().return_value
        bridge.project_dir = source.parent
        bridge.active = True
        buffers = {}

        def apply_change(file, offset, delete_len, text):
            raw = buffers.get(file)
            if raw is None:
                raw = (source.parent / file).read_bytes()
            updated = raw[:offset] + text.encode() + raw[offset + delete_len:]
            buffers[file] = updated
            return updated

        bridge.apply_change.side_effect = apply_change
        bridge.sync_full_tex.side_effect = buffers.__setitem__
        image = BytesIO()
        Image.new("RGB", (2, 2), "white").save(image, format="PNG")
        bridge.render_page_png.return_value = image.getvalue(), 1.0
        bridge.frame_page_count.return_value = 1
        bridge.extract_page_text.return_value = {"lines": []}
        self.addCleanup(studio.close)
        return serve_render_page(bridge)

    def test_direct_edit_resize_and_note_share_live_buffer_without_rebuild(self):
        source = self.directory / "main.tex"
        original = (b"\\documentclass{article}\n\\begin{document}\n"
                    b"Prose $x$ before the chart.\\includegraphics[width=0.8\\textwidth]{plot.png}\n"
                    b"\\end{document}\n")
        source.write_bytes(original)
        studio = Studio(self.directory / "studio")
        studio.select(source, "normal")
        studio.documents[source].snapshots["normal"] = "preview"
        bridge = self.mock_turbo(studio, source)
        at = original.index(b"$x$")
        with patch.object(studio, "build") as build, patch("server.mcp_server.TURBO_WRITE_DELAY", 60):
            _, field = studio.direct_edit(source, source, hashlib.sha256(original).hexdigest(),
                                           [at, at + 3], "$x$", "$y^2$", page=1)
            self.assertTrue(field["turbo"], field)
            self.assertEqual(field["edit_span"], [at, at + 5])
            _, resize = studio.app_action("update_figure", tex_path=source, page=1, line=3, new_width_ratio=0.5)
            self.assertTrue(resize["turbo"], resize)
            live = studio._turbo_writes[source].content
            self.assertIn(b"$y^2$ before the chart.\\includegraphics[width=0.5\\textwidth]", live)
            self.assertEqual(source.read_bytes(), original)
            _, note = studio.app_action("insert_at_anchor", tex_path=source, page=1, line=3,
                                        inline_char_offset=live.index(b" the chart"), insert_kind="remark",
                                        payload={"text": "Check scale"}, show_remarks=True)
            self.assertTrue(note["turbo"], note)
            self.assertTrue(note["show_remarks"])
            instrumented = bridge.sync_full_tex.call_args.args[1]
            self.assertIn(b"Check scale", instrumented)
            self.assertNotIn(b"% Check scale", instrumented)
            self.assertEqual(note["undo_count"], 3)
            build.assert_not_called()
        studio._flush_turbo_writes(source)
        self.assertIn(b"before\n% Check scale\nthe chart", source.read_bytes())

    def test_turbo_writeback_skips_poll_but_external_bytes_rebuild(self):
        source = self.directory / "main.tex"
        original = b"\\documentclass{article}\n\\begin{document}\nOld prose.\n\\end{document}\n"
        source.write_bytes(original)
        studio = Studio(self.directory / "studio")
        self.addCleanup(studio.close)
        self.assertEqual(studio.build(source)["status"], "ok")
        initial_build = studio.snapshot_for(source, "normal").build_id
        bridge = self.mock_turbo(studio, source)

        with ThreadPoolExecutor(max_workers=1) as executor:
            with studio.build_submission:
                request = executor.submit(studio.app_action, "turbo_edit_frame", tex_path=source,
                                          page=1, byte_offset=original.index(b"Old"), delete_len=3, insert_text="New")
                self.assertTrue(request.result(timeout=2)[1]["ok"])
        studio._flush_turbo_writes(source)
        self.assertEqual(source.read_bytes(), original.replace(b"Old", b"New"))
        self.assertFalse(studio.stale(source, "normal"))
        with patch.object(studio, "build", wraps=studio.build) as build:
            studio.state(tex_path=source, auto_compile=True)
            build.assert_not_called()
            # Editors can preserve both mtime and size. Compare the Turbo-written bytes as well.
            stamp = source.stat()
            external = original.replace(b"Old", b"Own")
            source.write_bytes(external)
            os.utime(source, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            self.assertTrue(studio.stale(source, "normal"))
            time.sleep(0.36)
            studio.state(tex_path=source, auto_compile=True)
            build.assert_called_once()
            self.assertTrue(build.call_args.kwargs["background"])
            studio.compiler.wait_idle()
        self.assertFalse(studio.stale(source, "normal"))
        self.assertNotEqual(studio.snapshot_for(source, "normal").build_id, initial_build)
        bridge.sync_full_tex.assert_called_with("main.tex", external)

    def test_consecutive_clicks_resolve_live_turbo_source_and_geometry(self):
        source = self.directory / "main.tex"
        original = b"\\documentclass{article}\n\\begin{document}\nOld ordinary prose.\n\\end{document}\n"
        source.write_bytes(original)
        studio = Studio(self.directory / "studio")
        self.addCleanup(studio.close)
        build = studio.build(source)
        self.assertEqual(build["status"], "ok", build)
        bridge = self.mock_turbo(studio, source)
        offset = original.index(b"Old")
        old_phrase = b"Old ordinary prose."

        def edit(phrase, previous, sha):
            words = phrase.split(" ", 2)
            lines = []
            for row, text in enumerate((" ".join(words[:2]), words[2])):
                top = 210 + row * 12
                lines.append({"text": text, "x0": 120, "x1": 120 + len(text) * 6, "y0": top, "y1": top + 10,
                              "baseline_y": top + 8, "chars": [
                                  {"c": ord(char), "x0": 120 + i * 6, "x1": 126 + i * 6}
                                  for i, char in enumerate(text)
                              ]})
            bridge.extract_page_text.return_value = {"lines": lines}
            frame = studio.app_action("turbo_edit_frame", tex_path=source, page=1, byte_offset=offset,
                                      delete_len=len(previous), insert_text=phrase, source_sha256=sha,
                                      include_text=True)[1]
            studio._turbo_writes[source].timer.cancel()
            new_raw = original.replace(old_phrase, phrase.encode())
            self.assertTrue(frame["ok"], frame)
            self.assertEqual(source.read_bytes(), original)
            self.assertEqual(frame["source_sha256"], hashlib.sha256(new_raw).hexdigest())
            return frame

        def click(frame, phrase):
            with patch("server.synctex_engine._extract_pdf_lines_fast", side_effect=AssertionError("stale PDF lines")):
                _, anchor = studio.app_action("resolve_paragraph_edit", tex_path=source, build_id=build["build_id"],
                                              page=1, x_bp=132, y_bp=227, clicked_word="ordinary")
            self.assertTrue(anchor["direct_editable"], anchor)
            self.assertEqual(anchor["tex_snippet"], phrase)
            self.assertEqual(anchor["source_sha256"], frame["source_sha256"])
            self.assertEqual(anchor["pdf_lines"], frame["text_lines"])
            self.assertEqual(anchor["clicked_line_index"], 1)
            self.assertEqual(anchor["clicked_char_in_line"], 2)
            self.assertEqual(anchor["paragraph_box_bp"][1::2], [210, 232])
            _, inverse = studio.synctex(build["build_id"], "inverse", page=1, x_bp=132, y_bp=227)
            self.assertEqual(inverse["source_sha256"], frame["source_sha256"])
            self.assertEqual(inverse["phrase_tex"], phrase.split()[2].rstrip("."))
            self.assertEqual(source.read_bytes(), original)

        first_text = "Live updated words."
        first = edit(first_text, old_phrase, hashlib.sha256(original).hexdigest())
        click(first, first_text)
        second_text = "Live updated language."
        second = edit(second_text, first_text.encode(), first["source_sha256"])
        click(second, second_text)

    def test_live_undo_redo_limit_exact_bytes_and_new_branch(self):
        source = self.directory / "main.tex"
        versions = [f"Café {index:02d}\r\n".encode() for index in range(13)]
        source.write_bytes(versions[0])
        studio = Studio(self.directory / "studio")
        bridge = self.mock_turbo(studio, source)

        def change(before, after, *, typing=False):
            return studio.app_action("turbo_edit_frame", tex_path=source, page=1, byte_offset=0,
                                     delete_len=len(before), insert_text=after.decode(), typing=typing,
                                     source_sha256=hashlib.sha256(before).hexdigest())[1]

        def history(action, expected, undo_count, redo_count):
            response = dispatch(studio, "tools/call", {"name": "latex_studio_app_action", "arguments": {
                "action": action, "tex_path": str(source), "page": 1, "dpi": 100,
            }})
            self.assertFalse(response.get("isError"), response)
            frame = response["structuredContent"]
            self.assertTrue(frame["ok"] and frame["turbo"], frame)
            self.assertEqual((frame["undo_count"], frame["redo_count"]), (undo_count, redo_count))
            self.assertEqual(frame["source_sha256"], hashlib.sha256(expected).hexdigest())
            self.assertEqual(studio._turbo_writes[source].content, expected)
            self.assertEqual(frame["text_lines"], [])
            with Image.open(BytesIO(base64.b64decode(frame["png_b64"]))) as png:
                png.verify()
            bridge.render_page_png.assert_called_with(1, 100)

        with patch.object(studio, "build") as build:
            for before, after in zip(versions, versions[1:]):
                change(before, after)
            state = studio.state(tex_path=source)
            self.assertEqual((state["can_undo"], state["can_redo"], state["undo_count"]), (True, False, 10))
            for index in range(11, 1, -1):
                history("undo", versions[index], index - 2, 12 - index)
            self.assertEqual(studio.app_action("undo", tex_path=source)[1]["reason"], "empty_history")
            for index in range(3, 13):
                history("redo", versions[index], index - 2, 12 - index)
            self.assertEqual(studio.app_action("redo", tex_path=source)[1]["reason"], "empty_history")
            history("undo", versions[11], 9, 1)
            change(versions[11], b"branch", typing=True)
            change(b"branch", b"branched", typing=True)
            self.assertFalse(studio.state(tex_path=source)["can_redo"])
            history("undo", versions[11], 9, 1)
            history("redo", b"branched", 10, 0)
            self.assertEqual(studio.app_action("redo", tex_path=source)[1]["reason"], "empty_history")
            build.assert_not_called()
        studio._flush_turbo_writes(source)
        self.assertEqual(source.read_bytes(), b"branched")

    def test_history_restores_multi_file_insert_and_remarks_via_pass_one(self):
        main = self.directory / "main.tex"
        section = self.directory / "section.tex"
        original_main = b"\\documentclass{article}\r\n\\begin{document}\r\n\\input{section}\r\n\\end{document}\r\n"
        original_section = b"Body.\r\n% Draft remark\r\n"
        main.write_bytes(original_main)
        section.write_bytes(original_section)
        studio = Studio(self.directory / "studio")
        bridge = self.mock_turbo(studio, main)
        with patch.object(studio, "build") as build:
            studio.app_action("insert_at_anchor", tex_path=main, file=section, line=1, insert_kind="figure",
                              payload={"path": "chart.pdf"})
            inserted = (main.read_bytes(), section.read_bytes())
            self.assertIn(b"\\usepackage{graphicx}", inserted[0])
            self.assertIn(b"\\includegraphics", inserted[1])
            studio.app_action("update_remark", tex_path=main, file=section, line=len(inserted[1].splitlines()),
                              new_text="Revised remark", show_remarks=True)
            revised = section.read_bytes()
            self.assertIn(b"% Revised remark", revised)

            _, state = studio.app_action("undo", tex_path=main)
            self.assertEqual(section.read_bytes(), inserted[1])
            self.assertEqual((state["undo_count"], state["redo_count"]), (1, 1))
            _, state = studio.app_action("undo", tex_path=main)
            self.assertEqual((main.read_bytes(), section.read_bytes()), (original_main, original_section))
            self.assertEqual((state["undo_count"], state["redo_count"]), (0, 2))
            studio.app_action("redo", tex_path=main)
            self.assertEqual((main.read_bytes(), section.read_bytes()), inserted)
            _, state = studio.app_action("redo", tex_path=main)
            self.assertEqual(section.read_bytes(), revised)
            self.assertEqual((state["undo_count"], state["redo_count"]), (2, 0))
            build.assert_called_with(main, wait=False, show_remarks=True, activate=False, origin="app")
            bridge.render_page_png.assert_not_called()

    def test_turbo_detection_is_cached_and_requires_wsl2(self):
        from server import turbo_bridge

        patcher = patch("server.turbo_bridge._probe_result", None)
        patcher.start()
        self.addCleanup(patcher.stop)
        listing = SimpleNamespace(stdout="  NAME       STATE    VERSION\r\n* Ubuntu     Running  2\r\n".encode("utf-16-le"))
        with patch("server.turbo_bridge.subprocess.run", side_effect=[listing, SimpleNamespace(returncode=0)]) as run:
            self.assertTrue(is_turbo_available())
            self.assertTrue(is_turbo_available())
            self.assertEqual(run.call_count, 2)
            probe = run.call_args.args[0][-1]
            self.assertIn("/texpresso/build/texpresso", probe)
            self.assertIn("/texpresso/build/texpresso-xetex", probe)
            self.assertIn("/bin/tectonic", probe)
        turbo_bridge._probe_result = None
        with patch("server.turbo_bridge.subprocess.run", side_effect=[listing, SimpleNamespace(returncode=1)]):
            self.assertFalse(is_turbo_available())
            probe = run.call_args.args[0][-1]
            for binary in ("build/texpresso", "build/texpresso-xetex", "bin/tectonic"):
                self.assertIn(f'{binary}"', probe)
        turbo_bridge._probe_result = None
        with patch("server.turbo_bridge.subprocess.run", return_value=SimpleNamespace(stdout=b"* Ubuntu Running 1")) as run:
            self.assertFalse(is_turbo_available())
            run.assert_called_once()
        turbo_bridge._probe_result = None
        with patch("server.turbo_bridge.subprocess.run", side_effect=FileNotFoundError):
            self.assertFalse(is_turbo_available())

    def test_unavailable_action_keeps_pdflatex_fallback(self):
        studio = Studio(self.directory / "studio")
        self.addCleanup(studio.close)
        with patch("server.mcp_server.is_turbo_available", return_value=False), patch("server.mcp_server.TurboSession") as session:
            _, status = studio.app_action("turbo_status")
            self.assertEqual(status, {"turbo_available": False, "turbo_active": False})
            state = studio.state(workspace_dir=str(self.directory), isolated=True)
            self.assertFalse(state["turbo_available"])
            self.assertFalse(state["turbo_active"])
            response = dispatch(studio, "tools/call", {"name": "latex_studio_app_action", "arguments": {
                "action": "turbo_edit_frame", "tex_path": "unopened.tex", "page": 1,
                "byte_offset": 0, "delete_len": 0, "insert_text": "x",
            }})
            self.assertEqual(response["structuredContent"], {"ok": False, "turbo_available": False,
                                                           "turbo_active": False, "fallback": "pdflatex"})
            session.assert_not_called()

    def test_turbo_health_reads_session_without_starting_one(self):
        main = self.directory / "main.tex"
        main.touch()
        studio = Studio(self.directory / "studio")
        self.addCleanup(studio.close)
        with patch("server.mcp_server.poll_turbo_availability",
                   side_effect=[(None, True), (False, False), (True, False), (True, False)]) as probe:
            def health():
                return studio.app_action("turbo_health", tex_path=main)[1]

            self.assertEqual(health()["turbo_status"], "checking")
            self.assertEqual(health(), {"turbo_available": False, "turbo_status": "offline",
                                        "detail": "runtime_unavailable"})
            self.assertEqual(health(), {"turbo_available": True, "turbo_status": "ready", "detail": ""})
            studio._turbo_sessions[main] = SimpleNamespace(active=False)
            self.assertEqual(health()["detail"], "session_disconnected")
            studio._turbo_sessions[main].active = True
            self.assertEqual(health()["turbo_status"], "ready")
            self.assertEqual(probe.call_count, 4)
            studio._turbo_sessions.clear()

    def test_flush_source_writes_pending_changes_without_a_build(self):
        main = self.directory / "main.tex"
        section = self.directory / "section.tex"
        main.write_bytes(b"old main")
        section.write_bytes(b"old section")
        studio = Studio(self.directory / "studio")
        self.addCleanup(studio.close)
        with patch.object(studio, "build") as build, patch("server.mcp_server.TURBO_WRITE_DELAY", 60):
            session = Mock()
            studio._turbo_sessions[main] = session
            studio._queue_turbo_write(main, main, b"old main", b"new main")
            studio._queue_turbo_write(main, section, b"old section", b"new section")
            for _ in range(2):
                self.assertEqual(studio.app_action("flush_source", tex_path=main)[1], {"ok": True})
            self.assertEqual((main.read_bytes(), section.read_bytes()), (b"new main", b"new section"))
            self.assertEqual(session.source_written.call_count, 2)
            self.assertFalse(studio._turbo_writes)

            studio._queue_turbo_write(main, section, b"new section", b"another edit")
            section.write_bytes(b"external")
            for _ in range(2):
                with self.assertRaisesRegex(ValueError, "changed on disk"):
                    studio.app_action("flush_source", tex_path=main)
            self.assertEqual(section.read_bytes(), b"external")
            build.assert_not_called()

    def test_turbo_writeback_preserves_external_edits(self):
        source = self.directory / "main.tex"
        source.write_bytes(b"original")
        studio = Studio(self.directory / "studio")
        self.addCleanup(studio.close)
        with patch("server.mcp_server.is_turbo_available", return_value=True), patch("server.mcp_server.TurboSession") as session:
            bridge = serve_render_page(session.return_value)
            bridge.apply_change.return_value = b"turbo"
            bridge.render_page_png.return_value = b"image", 1.0
            bridge.frame_page_count.return_value = 1
            arguments = dict(tex_path=source, page=1, byte_offset=0, delete_len=8, insert_text="turbo")
            self.assertTrue(studio.app_action("turbo_edit_frame", **arguments)[1]["ok"])
            self.assertEqual(source.read_bytes(), b"original")
            source.write_bytes(b"external")
            write = studio._turbo_writes[source]
            write.timer.join(timeout=2)
            self.assertFalse(write.timer.is_alive())
            self.assertEqual(source.read_bytes(), b"external")
            self.assertIn("changed on disk", studio.app_action("turbo_status", tex_path=source)[1]["source_write_error"])
            self.assertTrue(studio.app_action("turbo_edit_frame", **arguments)[1]["ok"])
            studio.close()
            self.assertEqual(source.read_bytes(), b"turbo")

    def test_turbo_char_span_uses_live_utf8_and_returns_pdf_line_metrics(self):
        source = self.directory / "main.tex"
        original = "Café 😀 word\r\n".encode()
        source.write_bytes(original)
        studio = Studio(self.directory / "studio")
        self.addCleanup(studio.close)
        live = original

        def change(_path, offset, delete_len, text):
            nonlocal live
            live = live[:offset] + text.encode() + live[offset + delete_len:]
            return live

        with patch("server.mcp_server.is_turbo_available", return_value=True), patch("server.mcp_server.TurboSession") as session:
            bridge = serve_render_page(session.return_value)
            bridge.apply_change.side_effect = change
            bridge.render_page_png.return_value = b"image", 1.0
            bridge.frame_page_count.return_value = 1
            bridge.extract_page_text.return_value = {"lines": [{
                "text": "茶😀", "x0": 10, "x1": 30, "y0": 40, "y1": 52, "baseline_y": 49,
                "chars": [{"c": ord("茶"), "x0": 10, "x1": 18}, {"c": ord("😀"), "x0": 20, "x1": 30}],
            }]}

            def edit(span, text, source_sha):
                response = dispatch(studio, "tools/call", {"name": "latex_studio_app_action", "arguments": {
                    "action": "turbo_edit_frame", "tex_path": str(source), "page": 1, "char_span": span,
                    "insert_text": text, "include_text": True, "source_sha256": source_sha,
                }})
                self.assertFalse(response.get("isError"), response)
                return response["structuredContent"]

            first = edit([5, 6], "茶雪", hashlib.sha256(original).hexdigest())
            bridge.apply_change.assert_called_with("main.tex", 6, 4, "茶雪")
            self.assertEqual(first["delta_bytes"], 2)
            second = edit([6, 7], "😀", first["source_sha256"])
            bridge.apply_change.assert_called_with("main.tex", 9, 3, "😀")
            expected = "Café 茶😀 word\r\n".encode()
            self.assertEqual(second["source_sha256"], hashlib.sha256(expected).hexdigest())
            self.assertEqual(second["byte_len"], len(expected))
            self.assertEqual(second["delta_bytes"], 1)
            self.assertGreater(second["turbo_revision"], first["turbo_revision"])
            self.assertEqual(second["text_lines"], [{
                "text": "茶😀", "x0_bp": 10, "x1_bp": 30, "y0_bp": 40, "y1_bp": 52,
                "baseline_y_bp": 49, "width_bp": 20, "char_xs_bp": [10, 20, 30],
            "char_rights_bp": [18, 30],
            }])
            studio._flush_turbo_writes(source)
            self.assertEqual(source.read_bytes(), expected)

    def test_normal_build_revision_waits_for_turbo_writeback(self):
        source = self.directory / "main.tex"
        original = b"\\documentclass{article}\n\\begin{document}\nOld prose.\n\\end{document}\n"
        source.write_bytes(original)
        studio = Studio(self.directory / "studio")
        self.addCleanup(studio.close)
        self.assertEqual(studio.build(source, wait=True)["status"], "ok")
        with patch("server.mcp_server.is_turbo_available", return_value=True), patch("server.mcp_server.TurboSession") as session:
            bridge = serve_render_page(session.return_value)
            bridge.apply_change.return_value = original.replace(b"Old", b"New")
            bridge.render_page_png.return_value = b"image", 1.0
            bridge.frame_page_count.return_value = 1
            _, frame = studio.app_action("turbo_edit_frame", tex_path=source, page=1,
                                         byte_offset=original.index(b"Old"), delete_len=3, insert_text="New")
            studio._turbo_writes[source].timer.cancel()
            self.assertEqual(studio.build(source, wait=True)["status"], "ok")
            self.assertLess(studio.public_doc(source, "normal")["turbo_revision"], frame["turbo_revision"])
            studio._flush_turbo_writes(source)
            self.assertEqual(studio.build(source, wait=True)["status"], "ok")
            self.assertEqual(studio.public_doc(source, "normal")["turbo_revision"], frame["turbo_revision"])

    def test_png_band_crop_keeps_exact_rows_and_falls_back(self):
        rows = [[(x * 7 + y * 13) % 256 for x in range(5)] for y in range(10)]
        for filters in (None, [1] * 10):
            png = png_rows(rows, filters)
            band, y0, y1, height = crop_png_band(png, 3, 7)
            with Image.open(BytesIO(png)) as full, Image.open(BytesIO(band)) as strip:
                self.assertEqual(strip.size, (5, 4))
                self.assertEqual(strip.tobytes(), full.crop((0, 3, 5, 7)).tobytes())
            self.assertEqual((y0, y1, height), (3, 7, 10))
        self.assertEqual(crop_png_band(png_rows(rows), 8, 99)[1:], (8, 10, 10))
        # The relay sends a full frame when the band is empty, the whole page, or needs the row above.
        self.assertIsNone(crop_png_band(png_rows(rows), 5, 5))
        self.assertIsNone(crop_png_band(png_rows(rows), 0, 10))
        self.assertIsNone(crop_png_band(png_rows(rows, [0, 0, 0, 2] + [0] * 6), 3, 7))
        self.assertIsNotNone(crop_png_band(png_rows(rows, [0, 0, 0, 0, 2] + [0] * 5), 3, 7))
        self.assertIsNone(crop_png_band(b"not a png", 0, 1))

    def test_relay_script_and_reader_carry_band_metadata(self):
        compile(_RELAY, "relay", "exec")
        self.assertIn("def crop_png_band(", _RELAY)
        self.assertIn('b"(als-band "', _RELAY)
        replies = Queue()
        stream = BytesIO(b"DONE-DUMP 0 999 1.0\nDATA 4 10 20 300\nPNG!DONE-TEXT 0 5 1.0\nDATA 2\n{}"
                         b"ERROR-DUMP 1 export failed\n")
        _relay_output(stream, replies, deque(maxlen=1), bytearray(), Lock())
        self.assertEqual(replies.get_nowait(), (b"DONE-DUMP 0 999 1.0\n", b"PNG!", (10, 20, 300)))
        self.assertEqual(replies.get_nowait(), (b"DONE-TEXT 0 5 1.0\n", b"{}", None))
        self.assertEqual(replies.get_nowait(), (b"ERROR-DUMP 1 export failed\n", None, None))
        self.assertIsNone(replies.get_nowait())

    def test_render_page_requests_band_and_skips_text(self):
        session = object.__new__(TurboSession)
        session._lock, session._remote = RLock(), "/tmp/als_turbo/test"
        strip = png_rows([[255] * 4] * 3)
        full = png_rows([[255] * 4] * 12)
        replies = [([b"DONE-DUMP", b"1", b"4096", b"1.0"], strip, (75, 78, 12)),
                   ([b"DONE-DUMP", b"1", str(len(full)).encode(), b"1.0"], full, None),
                   ([b"DONE-TEXT", b"1", b"0", b"1.0"], b'{"lines": [], "page_width_bp": 8}', None)]
        with patch.object(TurboSession, "_request", side_effect=replies) as request:
            fast = session.render_page(2, 108, include_text=False, clip_band_bp=[50, 51.5])
            settle = session.render_page(2, 144)
        self.assertEqual(request.call_args_list[0].args, (
            b'(als-band 75 78)\n(dump-page 1 108 "/tmp/als_turbo/test/.frame.png")\n', b"DUMP"))
        self.assertEqual(fast["png"], strip)
        self.assertEqual(fast["band_bp"], [50.0, 52.0])
        self.assertEqual(fast["band_px"], [75, 78])
        self.assertEqual(fast["page_px"], [4, 12])
        self.assertTrue(all(type(value) is int for value in fast["band_px"] + fast["page_px"]))
        self.assertEqual(fast["page_height_bp"], 8.0)
        self.assertNotIn("lines", fast)
        self.assertEqual([call.args[1] for call in request.call_args_list[1:]], [b"DUMP", b"TEXT"])
        self.assertIsNone(settle["band_bp"])
        self.assertIsNone(settle["band_px"])
        self.assertEqual(settle["page_px"], [4, 12])
        self.assertEqual(settle["page_height_bp"], 6.0)
        self.assertEqual(settle["lines"], [])
        self.assertGreaterEqual(settle["text_ms"], 0)
        for band in ([10, 5], [-1, 5], [0, float("nan")], ["a", 1], [1]):
            with self.subTest(band=band), self.assertRaises(ValueError):
                session.render_page(1, clip_band_bp=band)

    def test_turbo_edit_returns_only_overlapping_band_text_and_keeps_full_lookup_lazy(self):
        source = self.directory / "main.tex"
        source.write_text("Some prose.\n", encoding="utf-8")
        studio = Studio(self.directory / "studio")
        studio.select(source, "normal")
        studio.documents[source].snapshots["normal"] = "preview"
        bridge = self.mock_turbo(studio, source)
        session = object.__new__(TurboSession)
        session._lock, session._remote = RLock(), "/tmp/als_turbo/test"
        bridge.render_page.side_effect = session.render_page
        rows = [(1, 10, "A"), (8, 12, "B"), (12, 15, "C"), (18, 22, "D"), (20, 28, "E")]
        lines = [{"x0": 3, "y0": y0, "x1": 8, "y1": y1, "baseline_y": y1 - 1,
                  "chars": [{"c": char, "x0": 3, "x1": 8}]} for y0, y1, char in rows]
        full = png_rows([[255] * 4] * 60)
        strip = png_rows([[255] * 4] * 20)
        reply_strip = ([b"DONE-DUMP", b"0", b"4096"], strip, (20, 40, 60))
        reply_full = ([b"DONE-DUMP", b"0", str(len(full)).encode()], full, None)
        with patch.object(TurboSession, "_request", side_effect=[reply_full, reply_strip]) as request, \
                patch.object(session, "_page_text", return_value={"lines": lines}) as dump_text:
            for clip_raster in (False, True):
                with self.subTest(clip_raster=clip_raster):
                    _, frame = studio.app_action("turbo_edit_frame", tex_path=source, page=1,
                                                 byte_offset=0, delete_len=0, insert_text="", typing=True,
                                                 include_text=False, clip_band_bp=[10, 20], include_band_text=True,
                                                 clip_band_raster=clip_raster)
                    self.assertTrue(frame["ok"], frame)
                    self.assertEqual(frame["band_bp"], [10, 20] if clip_raster else None)
                    self.assertEqual(frame["text_band_bp"], [10, 20])
                    self.assertEqual([line["text"] for line in frame["text_lines"]], ["B", "C", "D"])
                    self.assertEqual(frame["text_lines"][0]["char_xs_bp"], [3, 8])
                    self.assertEqual(studio.documents[source].turbo_previews[1], ("preview", None))
            self.assertEqual(dump_text.call_count, 2)
            self.assertFalse(request.call_args_list[0].args[0].startswith(b"(als-band "))
            self.assertTrue(request.call_args_list[1].args[0].startswith(b"(als-band 20 40)"))

    def test_typing_frames_skip_text_until_a_click_needs_geometry(self):
        source = self.directory / "main.tex"
        original = b"\\documentclass{article}\n\\begin{document}\nOld ordinary prose.\n\\end{document}\n"
        source.write_bytes(original)
        studio = Studio(self.directory / "studio")
        self.addCleanup(studio.close)
        build = studio.build(source)
        self.assertEqual(build["status"], "ok", build)
        bridge = self.mock_turbo(studio, source)
        text = "Fast ordinary prose."
        rows = ("Fast ordinary", "prose.")
        bridge.extract_page_text.return_value = {"lines": [{
            "text": row, "x0": 120, "x1": 120 + len(row) * 6, "y0": 210 + index * 12, "y1": 220 + index * 12,
            "baseline_y": 218 + index * 12,
            "chars": [{"c": ord(char), "x0": 120 + i * 6, "x1": 126 + i * 6} for i, char in enumerate(row)],
        } for index, row in enumerate(rows)]}
        arguments = {"action": "turbo_edit_frame", "tex_path": str(source), "page": 1,
                     "byte_offset": original.index(b"Old"), "delete_len": 3, "insert_text": "Fast",
                     "dpi": 108, "include_text": False, "clip_band_bp": [162, 268]}
        rejected = dispatch(studio, "tools/call", {"name": "latex_studio_app_action", "arguments": {
            **arguments, "clip_band_bp": [268, 162]}})
        self.assertTrue(rejected.get("isError"), rejected)
        bridge.apply_change.assert_not_called()

        response = dispatch(studio, "tools/call", {"name": "latex_studio_app_action", "arguments": arguments})
        self.assertFalse(response.get("isError"), response)
        frame = response["structuredContent"]
        studio._turbo_writes[source].timer.cancel()
        bridge.render_page.assert_called_once_with(1, 108, include_text=False, clip_band_bp=[162, 268],
                                                   include_band_text=False, clip_band_raster=True)
        bridge.extract_page_text.assert_not_called()
        self.assertTrue(frame["ok"], frame)
        self.assertNotIn("text_lines", frame)
        self.assertNotIn("text_ms", frame)
        self.assertEqual((frame["dpi"], frame["band_bp"], frame["page_height_bp"]), (108, [162, 268], 792.0))

        # A click after the burst reads the live geometry once, then reuses it.
        for _ in range(2):
            with patch("server.synctex_engine._extract_pdf_lines_fast", side_effect=AssertionError("stale PDF lines")):
                _, anchor = studio.app_action("resolve_paragraph_edit", tex_path=source, build_id=build["build_id"],
                                              page=1, x_bp=132, y_bp=227, clicked_word="prose")
            self.assertTrue(anchor["direct_editable"], anchor)
            self.assertEqual(anchor["tex_snippet"], text)
            self.assertEqual([line["text"] for line in anchor["pdf_lines"]], list(rows))
        bridge.extract_page_text.assert_called_once_with(1)

        settle = studio.app_action("turbo_edit_frame", tex_path=source, page=1, byte_offset=0, delete_len=0,
                                   insert_text="", flush_source=True)[1]
        self.assertEqual([line["text"] for line in settle["text_lines"]], list(rows))
        self.assertIsNone(settle["band_bp"])
        self.assertEqual(settle["dpi"], 144)
        self.assertEqual(source.read_bytes(), original.replace(b"Old", b"Fast"))
        self.assertNotIn(source, studio._turbo_writes)

    def test_structural_edits_flag_page_invalidation_and_turbo_renders_later_pages(self):
        source = self.directory / "main.tex"
        original = (b"\\documentclass{article}\n\\begin{document}\n\\section{Methods}\nIntro prose.\n"
                    b"\\subsection{Facility}\\label{sec:facility}\nBody prose.\n\\end{document}\n")
        source.write_bytes(original)
        studio = Studio(self.directory / "studio")
        self.addCleanup(studio.close)
        build = studio.build(source)
        self.assertEqual(build["status"], "ok", build)
        bridge = self.mock_turbo(studio, source)
        bridge.frame_page_count.return_value = 3

        heading = studio.app_action("turbo_edit_frame", tex_path=source, page=2, byte_offset=original.index(b"\\subsection"),
                                    delete_len=len(b"\\subsection"), insert_text="\\section", dpi=144,
                                    include_text=False, clip_band_bp=[100, 140])[1]
        self.assertTrue(heading["ok"], heading)
        self.assertTrue(heading["structural_change"])
        self.assertEqual(heading["invalidate_after_page"], 2)
        self.assertEqual((heading["band_bp"], heading["band_px"], heading["page_px"]), ([100, 140], [200, 280], [2, 2]))

        prose = studio.app_action("turbo_edit_frame", tex_path=source, page=2, byte_offset=original.index(b"Intro"),
                                  delete_len=len(b"Intro"), insert_text="Opening", dpi=144, include_text=False)[1]
        self.assertTrue(prose["ok"], prose)
        self.assertFalse(prose["structural_change"])
        self.assertIsNone(prose["invalidate_after_page"])

        later = studio.app_action("turbo_render_page", tex_path=source, page=3, dpi=144, include_text=False)[1]
        self.assertTrue(later["ok"], later)
        self.assertEqual((later["page"], later["page_count"], later["dpi"]), (3, 3, 144))
        self.assertIn("png_b64", later)
        self.assertNotIn("text_lines", later)
        bridge.render_page.assert_called_with(3, 144, include_text=False, clip_band_bp=None,
                                             include_band_text=False, clip_band_raster=True)
        with self.assertRaises(ValueError):
            studio.app_action("turbo_render_page", tex_path=source, page=4, dpi=144)
        for write in list(studio._turbo_writes.values()):
            write.timer.cancel()

    def test_paragraph_split_writes_exact_line_endings_renders_full_frame_and_undoes_independently(self):
        for eol in (b"\n", b"\r\n"):
            with self.subTest(eol=eol), tempfile.TemporaryDirectory(dir=self.directory) as directory:
                root = Path(directory)
                source = root / "main.tex"
                original = eol.join((b"\\documentclass{article}", b"\\begin{document}",
                                     b"Puffs are triggered one at a time.", b"\\end{document}", b""))
                source.write_bytes(original)
                studio = Studio(root / "studio")
                self.addCleanup(studio.close)
                studio.select(source, "normal")
                studio.documents[source].snapshots["normal"] = "preview"
                bridge = self.mock_turbo(studio, source)
                at = original.index(b"triggered")
                split = studio.app_action("turbo_edit_frame", tex_path=source, page=1, byte_offset=at,
                                          delete_len=0, insert_text=(eol * 2).decode(), dpi=108, typing=True,
                                          include_text=False, clip_band_bp=[100, 140], flush_source=True)[1]
                self.assertTrue(split["ok"], split)
                self.assertEqual(source.read_bytes(), original[:at] + eol * 2 + original[at:])
                bridge.render_page.assert_called_once_with(1, 144, include_text=True, clip_band_bp=None,
                                                           include_band_text=False, clip_band_raster=True)
                self.assertIn("text_lines", split)
                self.assertEqual((split["structural_change"], split["invalidate_after_page"]), (True, 1))

                undo = studio.app_action("undo", tex_path=source, page=1)[1]
                studio.app_action("flush_source", tex_path=source)
                self.assertTrue(undo["ok"], undo)
                self.assertEqual((undo["structural_change"], undo["invalidate_after_page"]), (True, 1))
                self.assertEqual(source.read_bytes(), original)
                self.assertEqual(studio.app_action("undo", tex_path=source, page=1)[1]["reason"], "empty_history")

    def test_scoped_paragraph_break_follows_closing_brace_labels_and_comment(self):
        for command in ("section", "subsection", "subsubsection", "caption", "author"):
            with self.subTest(command=command):
                body = "\\" + command + r"[Short]{Measured \emph{lifetimes}"
                tail = r"} \label{first}\label{second} % keep this on the command line"
                source = body + tail + "\r\nFollowing prose."
                self.assertEqual(_scoped_paragraph_break_tail(source, len(body)), tail)
                self.assertIsNone(_scoped_paragraph_break_tail(source, len(body) - 3))

    def test_live_turbo_band_matches_full_frame_rows(self):
        if not is_turbo_available():
            self.skipTest("Ubuntu WSL2 TeXpresso installation is unavailable")
        source = self.directory / "band.tex"
        source.write_text("\\documentclass{article}\n\\begin{document}\n" + "Band crop words. " * 300
                          + "\n\\end{document}\n", encoding="utf-8")
        session = TurboSession(self.directory, source)
        self.addCleanup(session.close)
        full = session.render_page(1, 108, include_text=False)
        band = session.render_page(1, 108, include_text=False, clip_band_bp=[150, 260])
        self.assertIsNone(full["band_bp"])
        self.assertEqual(band["band_bp"], [150.0, 260.0])
        self.assertAlmostEqual(band["page_height_bp"], full["page_height_bp"])
        self.assertLess(len(band["png"]), len(full["png"]) / 2)
        with Image.open(BytesIO(full["png"])) as page, Image.open(BytesIO(band["png"])) as strip:
            self.assertEqual(strip.size, (page.width, 165))
            self.assertEqual(strip.tobytes(), page.crop((0, 225, page.width, 390)).tobytes())
        settle = session.render_page(1, 144)
        self.assertIsNone(settle["band_bp"])
        self.assertIn("Band crop words.", " ".join(line["text"] for line in settle["lines"]))

    def test_live_turbo_crash_recovery_stops_orphaned_engine_workers(self):
        if not is_turbo_available():
            self.skipTest("Ubuntu WSL2 TeXpresso installation is unavailable")
        name = f"reap{os.getpid()}x{time.monotonic_ns()}.tex"
        source = self.directory / name
        source.write_text("\\documentclass{article}\n\\begin{document}\nReap test words.\n\\end{document}\n",
                          encoding="utf-8")

        def engines():
            listing = subprocess.run(("wsl", "-d", "Ubuntu", "--exec", "ps", "-eo", "args"),
                                     capture_output=True, text=True, timeout=10).stdout
            return [line for line in listing.splitlines() if line.endswith(name)]

        session = TurboSession(self.directory, source)
        self.addCleanup(session.close)
        session.render_page(1, 72)
        self.assertTrue(engines())
        # A dead wsl.exe kills the relay but not TeXpresso's typesetting workers.
        session._process.kill()
        session._process.wait(timeout=5)
        self.assertIsNone(session.render_page(1, 72, include_text=False)["band_bp"])
        session.close()
        self.assertEqual(engines(), [])

    def test_live_turbo_recovers_missing_stage_and_replays_unsaved_source(self):
        if not is_turbo_available():
            self.skipTest("Ubuntu WSL2 TeXpresso installation is unavailable")
        source = self.directory / "recover.tex"
        original = b"\\documentclass{article}\n\\begin{document}\nOld buffer.\n\\end{document}\n"
        source.write_bytes(original)
        session = TurboSession(self.directory, source)
        self.addCleanup(session.close)
        session.render_page(1)
        session.sync_full_tex(source.name, original.replace(b"Old", b"Unsaved"))
        session._process.kill()
        session._process.wait(timeout=5)
        session._reap('rm -rf -- "$1"\n')
        frame = session.render_page(1)
        self.assertIn("Unsaved buffer.", " ".join(line["text"] for line in frame["lines"]))
        self.assertEqual(source.read_bytes(), original)

    def test_insert_turbo_queues_source_and_stages_assets_before_render(self):
        main = self.directory / "main.tex"
        source = self.directory / "body.tex"
        original = b"Body text.\n"
        main.write_bytes(b"\\documentclass{article}\n\\begin{document}\n\\input{body}\n\\end{document}\n")
        source.write_bytes(original)
        asset = self.directory / "imported.png"
        asset.write_bytes(b"new figure")
        studio = Studio(self.directory / "studio")
        studio.select(main, "normal")
        studio.documents[main].snapshots["normal"] = "fixture"
        bridge = self.mock_turbo(studio, main)
        args = dict(tex_path=main, file=str(source), line=1, page=1)
        with patch.object(studio, "build") as compile_pdf, patch("server.mcp_server.TURBO_WRITE_DELAY", 60):
            current = original
            for kind, payload, token in (
                ("inline_math", {"latex": "x=2"}, b"$x=2$"),
                ("cite", {"key": "source", "command": "cite"}, rb"\cite{source}"),
                ("ref", {"key": "eq:one"}, rb"\ref{eq:one}"),
                ("display_math", {"latex": "y=4"}, rb"\begin{equation}"),
                ("figure", {"path": asset.name, "caption": "Imported figure"}, rb"\includegraphics"),
            ):
                with self.subTest(kind=kind):
                    _, result = studio.app_action("insert_at_anchor", **args, insert_kind=kind, payload=payload,
                                                  source_sha256=hashlib.sha256(current).hexdigest())
                    self.assertTrue(result["turbo"])
                    self.assertEqual(result["dpi"], 144)
                    self.assertIn("text_lines", result)
                    current = studio._turbo_writes[source].content
                    self.assertIn(token, current)
                    self.assertEqual(result["source_sha256"], hashlib.sha256(current).hexdigest())
                    self.assertEqual(source.read_bytes(), original)
            bridge.stage_asset.assert_called_once_with(asset)
            self.assertIn(rb"\usepackage{graphicx}", studio._turbo_writes[main].content)
            _, restored = studio.app_action("undo", tex_path=main, page=1)
            self.assertTrue(restored["turbo"])
            self.assertNotIn(rb"\includegraphics", studio._turbo_writes[source].content)
            self.assertNotIn(main, studio._turbo_writes)
            studio._flush_turbo_writes(main)
            compile_pdf.assert_not_called()

    def test_remarks_turbo_only_writes_clean_source_and_returns_marker_rects(self):
        source = self.directory / "main.tex"
        original = b"\\documentclass{article}\n\\begin{document}\nBody. % Original comment\n\\end{document}\n"
        source.write_bytes(original)
        studio = Studio(self.directory / "studio")
        studio.select(source, "normal")
        studio.documents[source].snapshots["normal"] = "fixture"
        bridge = self.mock_turbo(studio, source)
        buffers = {}
        bridge.sync_full_tex.side_effect = buffers.__setitem__

        def extract(page):
            source = buffers.get("main.tex", b"").decode()
            text = "Body. [Note #1: Revised comment]" if "Revised" in source else "Body. [Note #1: Original comment]"
            return {"lines": [dict(text=text, x0=30, y0=40, x1=30 + 5 * len(text), y1=50, baseline_y=48,
                                    chars=[dict(c=c, x0=30 + 5*i, x1=35 + 5*i) for i, c in enumerate(text)])]}

        bridge.extract_page_text.side_effect = extract
        with patch.object(studio, "build") as compile_pdf, patch("server.mcp_server.TURBO_WRITE_DELAY", 60):
            _, on = studio.app_action("toggle_remarks", tex_path=source, page=1, show_remarks=True)
            self.assertTrue(on["turbo"])
            self.assertEqual(on["rendered_remarks"][0]["line"], 3)
            self.assertIn(rb"\usepackage{xcolor}", buffers[source.name])
            self.assertEqual(source.read_bytes(), original)
            _, update = studio.app_action("update_remark", tex_path=source, page=1, line=3, new_text="Revised comment")
            self.assertEqual(update["rendered_remarks"][0]["text"], "Revised comment")
            self.assertIn(b"% Revised comment", studio._turbo_writes[source].content)
            _, off = studio.app_action("toggle_remarks", tex_path=source, page=1, show_remarks=False)
            self.assertTrue(off["turbo"])
            self.assertFalse(off["show_remarks"])
            self.assertEqual(buffers[source.name], studio._turbo_writes[source].content)
            _, remove = studio.app_action("delete_remark", tex_path=source, page=1, line=3, show_remarks=True)
            self.assertTrue(remove["turbo"])
            self.assertEqual(remove["rendered_remarks"], [])
            studio._flush_turbo_writes(source)
            self.assertEqual(source.read_bytes(), original.replace(b" % Original comment", b""))
            compile_pdf.assert_not_called()

    @unittest.skipUnless(shutil.which("pdflatex"), "Requires pdflatex")
    def test_live_turbo_action_frames_show_inserted_figure_and_remarks(self):
        if not is_turbo_available():
            self.skipTest("Ubuntu WSL2 TeXpresso installation is unavailable")
        root = self.directory / "manuscript"
        root.mkdir()
        source = root / "main.tex"
        source.write_text("\\documentclass{article}\n\\usepackage{xcolor}\n\\begin{document}\n"
                          "A proof establishes the result. % Check the derivation\n\\end{document}\n", encoding="utf-8")
        studio = Studio(self.directory / "studio")
        self.addCleanup(studio.close)
        studio.select(source, "normal")
        studio.build(source, wait=True, origin="app")
        session = studio._turbo_session(root, source)
        session.render_page(1)
        figure = root / "new.png"
        Image.new("RGB", (48, 32), (255, 0, 0)).save(figure)
        args = dict(tex_path=source, page=1)

        with patch.object(studio, "build", wraps=studio.build) as compile_pdf:
            _, formula = studio.app_action("insert_at_anchor", **args, line=4, insert_kind="inline_math",
                                           payload={"latex": "x=43"})
            self.assertTrue(formula["turbo"], formula)
            self.assertIn("43", " ".join(line["text"] for line in formula["text_lines"]))
            _, on = studio.app_action("toggle_remarks", **args, show_remarks=True)
            self.assertEqual(on["rendered_remarks"][0]["text"], "Check the derivation")
            _, update = studio.app_action("update_remark", **args, line=4, new_text="Consult the reference")
            self.assertEqual(update["rendered_remarks"][0]["text"], "Consult the reference")
            _, remove = studio.app_action("delete_remark", **args, line=4)
            self.assertEqual(remove["rendered_remarks"], [])
            _, off = studio.app_action("toggle_remarks", **args, show_remarks=False)
            self.assertTrue(off["turbo"])
            _, image = studio.app_action("insert_at_anchor", **args, line=4, insert_kind="figure",
                                          payload={"path": figure.name, "caption": "A newly added figure"})
            self.assertTrue(image["turbo"], image)
            self.assertIn("A newly added figure", " ".join(line["text"] for line in image["text_lines"]))
            with Image.open(BytesIO(base64.b64decode(image["png_b64"]))) as png:
                original_area = png.convert("RGB").tobytes().count(b"\xff\0\0")
                self.assertGreater(original_area, 0)
            _, live = studio._edit_source(source, source)
            figure_line = live[:live.index(b"\\includegraphics")].count(b"\n") + 1
            _, resize = studio.app_action("update_figure", **args, line=figure_line, new_width_ratio=0.4)
            self.assertTrue(resize["turbo"])
            with Image.open(BytesIO(base64.b64decode(resize["png_b64"]))) as png:
                resized_area = png.convert("RGB").tobytes().count(b"\xff\0\0")
                self.assertTrue(0 < resized_area < original_area / 2)
            _, live = studio._edit_source(source, source)
            start = live.index(b"$x=43$")
            _, direct = studio.direct_edit(source, source, hashlib.sha256(live).hexdigest(),
                                            [start, start + 6], "$x=43$", "$x=87$", page=1)
            self.assertTrue(direct["turbo"])
            self.assertIn("87", " ".join(line["text"] for line in direct["text_lines"]))
            second = root / "another.png"
            Image.new("RGB", (48, 32), "blue").save(second)
            _, warm_figure = studio.app_action("insert_at_anchor", **args, line=5, insert_kind="figure",
                                                payload={"path": second.name, "caption": "Second imported figure"})
            self.assertTrue(warm_figure["turbo"], warm_figure)
            self.assertIn("Second imported figure", " ".join(line["text"] for line in warm_figure["text_lines"]))
            compile_pdf.assert_not_called()
        studio._flush_turbo_writes(source)
        self.assertNotIn("Note ", source.read_text(encoding="utf-8"))
        print("Turbo action frames (warm WSL, 144 DPI with text): " + ", ".join(
            f"{name} {frame['elapsed_ms']:.1f} ms" for name, frame in (
                ("formula", formula), ("remarks on", on), ("update", update), ("delete", remove),
                ("remarks off", off), ("first figure with graphicx load", image), ("resize", resize),
                ("direct edit", direct), ("warm figure", warm_figure),
            )
        ))

    def test_live_turbo_puff_fast_typing_frames_benchmark(self):
        puff = Path(r"D:\Projects\Puff")
        if not is_turbo_available() or not (puff / "main_v2.tex").is_file():
            self.skipTest("Ubuntu WSL2 TeXpresso installation or the Puff fixture is unavailable")
        original = puff_fingerprint(puff)
        self.addCleanup(lambda: self.assertEqual(puff_fingerprint(puff), original))
        project = self.directory / "puff"
        shutil.copytree(puff, project, ignore=shutil.ignore_patterns(".git"))
        source = project / "main_v2.tex"
        raw = source.read_bytes()
        offset = raw.index(b"one transition")
        studio = Studio(self.directory / "studio")
        self.addCleanup(studio.close)

        def edit(delete, insert, **options):
            started = time.perf_counter()
            result = dispatch(studio, "tools/call", {"name": "latex_studio_app_action", "arguments": {
                "action": "turbo_edit_frame", "tex_path": str(source), "page": 1, "byte_offset": offset,
                "delete_len": delete, "insert_text": insert, "typing": True, **options,
            }})
            self.assertFalse(result.get("isError"), result)
            frame = result["structuredContent"]
            self.assertTrue(frame["ok"], frame)
            return frame, (time.perf_counter() - started) * 1000

        first, _ = edit(0, "")
        line = next(line for line in first["text_lines"] if "transition" in line["text"])
        band = [max(0, line["y0_bp"] - 48), line["y1_bp"] + 48]
        modes = {"full": {"dpi": 144, "include_text": True},
                 "fast": {"dpi": 144, "include_text": False, "include_band_text": True, "clip_band_bp": band}}
        samples = {name: {"server": [], "tool": [], "bytes": []} for name in modes}
        for _ in range(2):  # Warm both paths before measuring.
            for options in modes.values():
                edit(0, "x", **options)
                edit(1, "", **options)
        for _ in range(6):
            for name, options in modes.items():
                for delete, insert in ((0, "x"), (1, "")):
                    frame, tool_ms = edit(delete, insert, **options)
                    samples[name]["server"].append(frame["elapsed_ms"])
                    samples[name]["tool"].append(tool_ms)
                    samples[name]["bytes"].append(len(frame["png_b64"]))
                    if name == "fast":
                        self.assertEqual(frame["dpi"], 144)
                        self.assertLessEqual(frame["band_bp"][0], band[0])
                        self.assertGreaterEqual(frame["band_bp"][1], band[1])
                        self.assertEqual(frame["text_band_bp"], frame["band_bp"])
                        self.assertTrue(frame["text_lines"])
                        top, bottom = frame["text_band_bp"]
                        self.assertTrue(all(line["y0_bp"] < bottom and line["y1_bp"] > top
                                            for line in frame["text_lines"]))
                        with Image.open(BytesIO(base64.b64decode(frame["png_b64"]))) as strip:
                            strip.verify()
                    else:
                        self.assertIsNone(frame["band_bp"])
                        self.assertTrue(frame["text_lines"])
        median = {name: {key: statistics.median(values) for key, values in sample.items()}
                  for name, sample in samples.items()}
        self.assertLess(median["fast"]["server"], median["full"]["server"])
        self.assertLess(median["fast"]["bytes"], median["full"]["bytes"] / 3)
        settle, _ = edit(0, "")
        self.assertTrue(settle["text_lines"])
        self.assertIsNone(settle["band_bp"])
        studio.close()
        self.assertEqual(source.read_bytes(), raw)
        print(f"Turbo Puff typing frames (median of 12 warm edits): full 144 DPI + text "
              f"{median['full']['server']:.1f} ms server / {median['full']['tool']:.1f} ms tool / "
              f"{median['full']['bytes'] / 1024:.0f} KiB; fast 144 DPI band + band text "
              f"{median['fast']['server']:.1f} ms server / {median['fast']['tool']:.1f} ms tool / "
              f"{median['fast']['bytes'] / 1024:.0f} KiB")

    def test_live_turbo_native_font_unicode(self):
        if not is_turbo_available():
            self.skipTest("Ubuntu WSL2 TeXpresso installation is unavailable")
        source = self.directory / "native.tex"
        prose = "Office, effective, affine, “quoted”, ‘single’, en–dash, em—dash."
        source.write_text(
            "\\documentclass{article}\n\\begin{document}\n"
            '\\font\\previewfont="[lmroman10-regular.otf]" at 10pt\n'
            f"\\previewfont {prose}\\par\n\\XeTeXgenerateactualtext=1\n{prose}\n"
            "\\end{document}\n",
            encoding="utf-8",
        )
        session = TurboSession(self.directory, source)
        self.addCleanup(session.close)
        self.assertEqual(session.page_count(), 1)
        lines = session.extract_page_text(1)["lines"]
        self.assertEqual([line["text"] for line in lines].count(prose), 2)
        changed = prose.replace("effective", "different")
        source.write_bytes(source.read_bytes().replace(prose.encode(), changed.encode()))
        session.sync_project_tex(set())
        self.assertEqual([line["text"] for line in session.extract_page_text(1)["lines"]].count(changed), 2)

    def test_live_turbo_puff_unicode_frames_and_revert(self):
        puff = Path(r"D:\Projects\Puff")
        if not is_turbo_available() or not (puff / "main_v2.tex").is_file():
            self.skipTest("Ubuntu WSL2 TeXpresso installation or the Puff fixture is unavailable")
        original = puff_fingerprint(puff)
        self.addCleanup(lambda: self.assertEqual(puff_fingerprint(puff), original))
        project = self.directory / "puff"
        shutil.copytree(puff, project, ignore=shutil.ignore_patterns(".git"))
        source = project / "main_v2.tex"
        raw = source.read_bytes()
        studio = Studio(self.directory / "studio")
        self.addCleanup(studio.close)

        def edit(page, offset=0, delete=0, insert="", include_text=False):
            result = dispatch(studio, "tools/call", {"name": "latex_studio_app_action", "arguments": {
                "action": "turbo_edit_frame", "tex_path": str(source), "page": page,
                "byte_offset": offset, "delete_len": delete, "insert_text": insert, "include_text": include_text,
            }})
            self.assertFalse(result.get("isError"), result)
            frame = result["structuredContent"]
            self.assertTrue(frame["ok"], frame)
            self.assertGreaterEqual(frame["page_count"], 3)
            return frame

        first = edit(1, include_text=True)
        session = studio._turbo_sessions[source]
        lines = session.extract_page_text(1)["lines"]
        self.assertEqual([line["text"] for line in first["text_lines"]], [line["text"] for line in lines])
        for line in first["text_lines"]:
            self.assertEqual(len(line["char_xs_bp"]), len(line["text"]) + 1)
        self.assertGreater(session.extract_page_text(1)["page_width_bp"], 0)
        text = " ".join(line["text"] for line in lines if not line["text"].strip().isdigit())
        self.assertRegex(text, r"subcritical transition governed by stochastic processes(?: figure \d+)? "
                               r"\(Avila et al\. 2011\)\. Below the onset")
        self.assertIn("sufficiently", text)
        chars = [chr(char["c"]) for line in lines for char in line["chars"]]
        clean = sum(char != "\ufffd" and not unicodedata.category(char).startswith("C") for char in chars)
        self.assertGreaterEqual(clean / len(chars), 0.98)
        self.assertNotRegex(session.tex_log, r"(?im)^.*Warning: .*undefined")
        self.assertTrue(studio.state(tex_path=str(source))["turbo_active"])

        third = edit(3)
        page_three_text = " ".join(line["text"] for line in session.extract_page_text(3)["lines"])
        page_three_word = next(match for match in re.finditer(rb"\b([a-zA-Z]{7,}) [a-zA-Z]{5,}\b", raw)
                               if raw.count(match[0]) == 1 and match[0].decode() in page_three_text)
        timings = {}
        for page, needle, old, new, baseline in (
            (1, b"one transition", b"one", "new", first),
            (3, page_three_word[0], page_three_word[1], "apparatus", third),
        ):
            with self.subTest(page=page):
                offset = raw.index(needle)
                edit(page, offset, len(old), new)
                edit(page, offset, len(new), old.decode())
                changed = edit(page, offset, len(old), new, include_text=page == 1)
                restored = edit(page, offset, len(new), old.decode())
                timings[page] = changed["elapsed_ms"]
                if page == 1:
                    self.assertRegex(" ".join(line["text"] for line in changed["text_lines"]),
                                     r"\bsupercritical(?: \d+)? new(?: \d+)? transition\b")
                with Image.open(BytesIO(base64.b64decode(changed["png_b64"]))) as image:
                    image.verify()
                self.assertNotEqual(changed["png_b64"], baseline["png_b64"])
                self.assertLess(timings[page], 120)
                self.assertEqual(restored["png_b64"], baseline["png_b64"])

        offset = raw.index(b"one transition")
        changed = edit(1, offset, 3, "new")
        write = studio._turbo_writes[source]
        write.timer.join(timeout=2)
        self.assertEqual(source.read_bytes(), raw[:offset] + b"new" + raw[offset + 3:])
        _, undone = studio.app_action("undo", tex_path=source, page=1)
        self.assertTrue(undone["turbo"], undone)
        self.assertEqual(undone["png_b64"], first["png_b64"])
        self.assertEqual(undone["source_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(undone["text_lines"], first["text_lines"])
        _, redone = studio.app_action("redo", tex_path=source, page=1)
        self.assertTrue(redone["turbo"], redone)
        self.assertEqual(redone["png_b64"], changed["png_b64"])
        self.assertEqual(redone["source_sha256"], changed["source_sha256"])
        session._process.kill()
        session._process.wait(timeout=5)
        self.assertEqual(edit(1)["png_b64"], changed["png_b64"])
        self.assertEqual(edit(1, offset, 3, "one")["png_b64"], first["png_b64"])
        studio.close()
        self.assertEqual(source.read_bytes(), raw)
        if len(timings) == 2:
            print(f"Turbo Puff: {clean}/{len(chars)} clean characters ({clean / len(chars):.2%}), "
                  f"warm Page 1 with text {timings[1]:.3f} ms, warm Page 3 {timings[3]:.3f} ms, "
                  f"undo {undone['elapsed_ms']:.3f} ms, redo {redone['elapsed_ms']:.3f} ms")


def make_pdf(path, second="Second page", rotation=0):
    with fitz.open() as document:
        page = document.new_page(width=300, height=400)
        page.insert_text((50, 50), "First page")
        page.draw_rect(fitz.Rect(30, 70, 90, 130), color=None, fill=(1, 0, 0))
        page.draw_rect(fitz.Rect(30, 270, 90, 330), color=None, fill=(0, 0, 1))
        page.set_rotation(rotation)
        page = document.new_page(width=300, height=400)
        page.insert_text((50, 50), second)
        document.save(path)


def make_sync(path):
    def sp(point):
        return round(point * 65536 * 72.27 / 72)
    rows = [
        "SyncTeX Version:1", "Input:1:./main.tex", "Magnification:1000", "Unit:1",
        f"X Offset:{sp(2)}", f"Y Offset:{sp(3)}", "Content:", "{1",
        f"(1,3:{sp(48)},{sp(97)}:{sp(170)},{sp(10)},{sp(2)}",
        f"x1,3:{sp(58)},{sp(97)}", ")", "}1",
    ]
    with gzip.open(path, "wt", encoding="utf-8") as stream:
        stream.write("\n".join(rows))



class LayoutAndSuperpowerTests(TemporaryCase):
    def test_jfm_banner_no_false_positive(self):
        with fitz.open() as pdf:
            for index in range(9):
                page = pdf.new_page()
                if index == 3:
                    page.insert_text((40, 80), "Focus on Fluids articles must not exceed this page length")
            snapshot = SimpleNamespace(pdf=pdf.tobytes())
        self.assertFalse(any(a["kind"] == "page_limit" for a in analyze_layout(snapshot)["layout_alerts"]))
        alerts = analyze_layout(snapshot, page_limit=4)["layout_alerts"]
        limits = [a for a in alerts if a["kind"] == "page_limit"]
        self.assertEqual([(a["page"], a["severity"]) for a in limits], [(4, "warning")])
        self.assertFalse(analyze_layout(snapshot, mode="diff", page_limit=4)["layout_alerts"])

    def test_lineno_margin_ignored(self):
        with fitz.open() as pdf:
            page = pdf.new_page()
            line = "A representative line of manuscript body text"
            width = fitz.get_text_length(line)
            for index in range(7):
                y = 100 + index * 20
                page.insert_text((28, y), str(index + 1))
                page.insert_text((480 - width, y), line)
            snapshot = SimpleNamespace(pdf=pdf.tobytes())
            self.assertFalse(analyze_layout(snapshot)["layout_alerts"])
            page.insert_text((515 - width, 260), line)
            snapshot.pdf = pdf.tobytes()
        warnings = analyze_layout(snapshot)["layout_alerts"]
        self.assertEqual(len(warnings), 1)
        warning = warnings[0]
        self.assertEqual(warning["kind"], "margin_protrusion")
        self.assertAlmostEqual(warning["excess_bp"], 35, delta=0.2)
        x, y, width, height = warning["crop_box_bp"]
        self.assertGreater(x + width, 515)
        self.assertTrue(y < 260 < y + height < 280)

    def test_layout_guard_delta_only(self):
        studio = Studio(self.directory / "state")
        self.addCleanup(studio.close)
        path = self.directory / "main.tex"
        path.write_text("", encoding="utf-8")
        studio.select(path, "normal")
        record = studio.documents[path]
        record.snapshots["normal"] = "new-build"
        old = dict(fingerprint="old", excess_bp=7, page=1, crop_box_bp=[0, 0, 10, 10],
                   message="既有提示", severity="warning")
        new = dict(old, fingerprint="new", message="新增提示")
        fingerprint_values, _, _ = alert_delta([old], {})
        _, alerts, count = alert_delta([dict(old, excess_bp=7.9), new], fingerprint_values)
        self.assertEqual((alerts, count), ([new], 1))
        guard = dict(agent_new_alerts=alerts, preexisting_count=count, inspect_targets=[])
        result = dict(build_id="new-build", layout_guard=guard)
        report = studio.take_layout_guard(path, result.copy())
        self.assertEqual(report.count("[Layout Guard]"), 1)
        self.assertIn("新增提示", report)
        self.assertNotIn('既有提示"', report)
        self.assertEqual(studio.take_layout_guard(path, result.copy()), "")
        self.assertEqual(alert_delta([dict(old, excess_bp=8)], fingerprint_values)[1][0]["excess_bp"], 8)

    def test_overfull_crop_uses_widest_rendered_line_and_masks_vector_labels(self):
        path = self.directory / "main.tex"
        source = "A long paragraph\n" + r"\begin{figure}" + "\n" + r"\end{figure}"
        with fitz.open() as pdf:
            page = pdf.new_page()
            for index in range(8):
                line = "Normal paragraph line"
                page.insert_text((480 - fitz.get_text_length(line), 100 + index * 20), line)
            page.insert_text((460, 290), "Overflowing formula")
            page.insert_text((488, 390), "Vector axis label")
            snapshot = SimpleNamespace(pdf=pdf.tobytes(), tex_path=path,
                                       forward=lambda _, n: {"page": 1, "rects_bp": (
                                           [[70, 80, 410, 232]] if n == 1 else [[430, 350, 155, 60]])})
        diagnostics = {"overfull_boxes": [{"file": str(path), "line": 1, "excess_pt": 12.5}]}
        report = analyze_layout(snapshot, diagnostics, tex_sources={str(path): source})
        boxes = [a for a in report["layout_alerts"] if a["kind"] == "overfull_box"]
        self.assertEqual(len(boxes), 1)
        _, top, _, height = boxes[0]["crop_box_bp"]
        self.assertTrue(245 < top < 290 < top + height < 320)
        margins = [a for a in report["layout_alerts"] if a["kind"] == "margin_protrusion"]
        self.assertEqual(len(margins), 1)
        self.assertLess(margins[0]["crop_box_bp"][1], 290)

    def test_agent_targets_starred_construct_edits_only(self):
        path = self.directory / "main.tex"
        old = "\n".join([r"% \includegraphics{hidden}", r"\begin{align*}", "x=1", r"\end{align*}", "prose"])
        new = old.replace("hidden", "comment").replace("x=1", "x=2").replace("prose", "other prose")
        with fitz.open() as pdf:
            page = pdf.new_page()
            snapshot = SimpleNamespace(pdf=pdf.tobytes(), tex_path=path,
                                       page_sizes=[(page.rect.width, page.rect.height)],
                                       forward=lambda _, n: {"page": 1, "rects_bp": [[75, n * 60, 120, 12]]})
        options = {"old_tex": old, "new_tex": new}
        self.assertEqual(analyze_layout(snapshot, origin="app", **options)["inspect_targets"], [])
        targets = analyze_layout(snapshot, origin="agent", **options)["inspect_targets"]
        self.assertEqual(len(targets), 1)
        self.assertEqual(targets[0]["crop_box_bp"][1], 172)

    def test_custom_red_macro_and_pdf_links(self):
        source = r"""\documentclass[lineno]{jfm}
\newcommand{\note}[1]{{\color{red}[#1]}}
[0, 1] \note{value at $2.5\times 10^{-3}$}
% \note{ignored}
"""
        file = str(self.directory / "main.tex")
        with fitz.open() as pdf:
            page = pdf.new_page()
            for y, value, color in [(100, "JFM magenta", (1, 0, 1)), (150, "Linked citation", (1, 0, 0)),
                                    (200, "Other draft", (1, 0, 0))]:
                page.insert_text((40, y), value, color=color)
            page.insert_link({"kind": fitz.LINK_URI, "from": fitz.Rect(35, 125, 170, 155), "uri": "https://example.test"})
            snapshot = SimpleNamespace(pdf=pdf.tobytes(), inverse=lambda *a: {"file": file, "line_start": 5})
        sources = {file: source}
        markers = draft_markers(sources, parse_tex_macros(sources), snapshot)
        self.assertEqual([(m["line"], m["text"]) for m in markers],
                         [(3, r"value at $2.5\times 10^{-3}$"), (5, "Other draft")])

    def test_symbol_macro_vs_literal(self):
        path = self.directory / "main.tex"
        path.write_text("\n".join([
            r"\newcommand{\taud}{\tau_{\mathrm{d}}}", r"\begin{document}",
            r"Use $\taud$ here.", r"Use $\tau_d$ and $\tau_{\text{d}}$ there.", r"\end{document}",
        ]), encoding="utf-8")
        studio = Studio(self.directory / "state")
        self.addCleanup(studio.close)
        _, packet = studio.prepare_superpower("checkup_symbol", str(path))
        report, _ = studio.get_audit_packet(packet["packet_id"], "symbol")
        self.assertIn("宏与字面量混用", report)
        self.assertIn(r"\tau_d", report)
        self.assertIn("main.tex:4", report)

    def test_superpower_packet_pagination(self):
        path = self.directory / "main.tex"
        path.write_text("\n".join(r"\[x = " + "正" * 450 + r"\]" for _ in range(50)), encoding="utf-8")
        studio = Studio(self.directory / "state")
        self.addCleanup(studio.close)
        _, result = studio.prepare_superpower("checkup_all", str(path))
        self.assertLess(len(result["user_prompt"]), 280)
        packet_id = result["packet_id"]
        self.assertRegex(packet_id, r"^pkt_\d+_[0-9a-f]{6}$")
        report, meta = studio.get_audit_packet(packet_id)
        self.assertIn("请使用 section 分别读取", report)
        self.assertIn("dimension", meta["sections"])
        report, meta = studio.get_audit_packet(packet_id, "dimension")
        self.assertLess(len(report.encode("utf-8")), 45_000)
        self.assertEqual(meta["next_chunk"], 2)
        path.write_text("changed", encoding="utf-8")
        report, meta = studio.get_audit_packet(packet_id, "dimension", chunk=2)
        self.assertTrue(meta["stale"])
        self.assertTrue(report.startswith("⚠ 数据包已过时"))
        self.assertLess(len(report.encode("utf-8")), 45_000)
        for _ in range(studio.superpowers.max_packets):
            studio.prepare_superpower("checkup_symbol", str(path))
        with self.assertRaisesRegex(ValueError, "已过期"):
            studio.get_audit_packet(packet_id)

    def test_claim_context_and_report_only_citation_scopes(self):
        path = self.directory / "main.tex"
        path.write_text(r"""\documentclass[lineno]{jfm}
\title{Fluid flow}
\newcommand{\note}[1]{{\color{red}#1}}
\begin{document}
\begin{abstract}A study of boundary forces.\end{abstract}
The force is \note{value} \cite{measured}.



Other details are discussed by \cite{general}.
\end{document}
""", encoding="utf-8")
        (self.directory / "sources.bib").write_text(
            "@article{measured, author={Author}, title={Flow}, journal={JFM}, year={2025}}\n"
            "@article{general, title={Details}}\n@article{unused, title={Unused}}", encoding="utf-8")
        studio = Studio(self.directory / "state")
        self.addCleanup(studio.close)
        _, packet = studio.prepare_superpower("citation_claim", str(path), claim_text="Broken formula",
                                             tex_snippet=r"Force scales as $\tau_d$.", page=4, line_start=6)
        claim, _ = studio.get_audit_packet(packet["packet_id"])
        for text in (r"$\tau_d$", "Fluid flow", "boundary forces", "measured", "第 4 页",
                     "【支撑证据】", "【反例 / 适用边界与争议】", "Report-Only"):
            self.assertIn(text, claim)
        for scope in ("placeholders", "full"):
            _, packet = studio.prepare_superpower("citation_audit", str(path), audit_scope=scope)
            report, _ = studio.get_audit_packet(packet["packet_id"])
            self.assertIn("页码、图号或公式编号", report)
            self.assertIn(r"\cite{measured}", report)
            self.assertEqual(r"\cite{general}" in report, scope == "full")
        _, packet = studio.prepare_superpower("gatekeeper", str(path),
                                             page_limit=4)
        report, _ = studio.get_audit_packet(packet["packet_id"])
        self.assertIn("上限：4", report)
        self.assertIn("measured · 信息：缺少 doi", report)
        self.assertNotIn("unused", report)

    def test_gatekeeper_target_journal_persisted(self):
        path = self.directory / "main.tex"
        path.write_text(r"\documentclass{article}", encoding="utf-8")
        data = self.directory / "data"
        studio = Studio(data)
        self.addCleanup(studio.close)
        studio.select(path, "normal")
        _, packet = studio.prepare_superpower("gatekeeper", str(path), target_journal="  JFM Rapids  ")
        report, _ = studio.get_audit_packet(packet["packet_id"], "gatekeeper")
        self.assertIn("目标期刊 / 栏目：JFM Rapids", report)
        self.assertIn("Declaration of interests / Data availability", report)
        self.assertEqual(studio.public_doc(path, "normal")["target_journal"], "JFM Rapids")
        reloaded = Studio(data)
        self.addCleanup(reloaded.close)
        self.assertEqual(reloaded.public_doc(path, "normal")["target_journal"], "JFM Rapids")


class CheckpointTests(TemporaryCase):
    def setUp(self):
        super().setUp()
        self.checkpoints = Checkpoints(self.directory / "data", min_age_s=0)
        self.main = self.directory / "main.tex"

    def record(self, content, **options):
        self.main.write_bytes(content)
        return self.checkpoints.record(self.main, **options)

    def test_baseline_crlf_round_trip_and_line_stats(self):
        baseline = self.record(b"first\r\nsecond\r\n")
        self.assertEqual(baseline["kind"], "baseline")
        self.assertIsNone(baseline["prev_id"])
        self.assertEqual(self.checkpoints.status(self.main)["checkpoints_seq"], 1)
        changed = self.record(b"first\nchanged\n")
        self.assertEqual(changed["stats"], {"added_lines": 1, "deleted_lines": 1})
        lf = self.record(b"first\r\nchanged\r\n", origin="manual")
        self.assertEqual(lf["stats"], {"added_lines": 0, "deleted_lines": 0})
        self.main.write_bytes(b"")
        self.assertIsNone(self.checkpoints.record(self.main))
        self.checkpoints.restore(self.main, baseline["id"])
        self.assertEqual(self.main.read_bytes(), b"first\r\nsecond\r\n")
        self.assertEqual(self.checkpoints.list_entries(self.main)["entries"][0]["kind"], "restore_backup")

    def test_poll_before_agent_compile_promotes_without_losing_pre_edit(self):
        baseline = self.record(b"A")
        before_agent = self.record(b"B")
        polled = self.record(b"C")
        agent = self.checkpoints.record(self.main, origin="agent", build_id="first-pass")
        self.assertEqual(agent["id"], polled["id"])
        self.assertEqual(agent["kind"], "agent")
        self.assertEqual(agent["build_id"], "first-pass")
        self.assertEqual(agent["prev_id"], before_agent["id"])
        self.assertEqual(self.checkpoints.read_flattened_tex(self.main, before_agent["id"]), "B")
        self.checkpoints.enrich_head_label(self.main, "  Reworked the introduction  ")
        history = self.checkpoints.list_entries(self.main)
        self.assertEqual([entry["id"] for entry in history["entries"]],
                         [agent["id"], before_agent["id"], baseline["id"]])
        self.assertEqual(history["entries"][0]["label"], "Agent：Reworked the introduction")

    def test_only_subsequent_autos_coalesce(self):
        self.record(b"A")
        first = self.record(b"B")
        second = self.record(b"C\n")
        third = self.record(b"B\nD", origin="app")
        self.assertNotEqual(third["id"], second["id"])
        self.assertEqual(third["prev_id"], first["id"])
        self.assertEqual(third["stats"], {"added_lines": 1, "deleted_lines": 0})
        history = self.checkpoints.list_entries(self.main)
        self.assertEqual(len(history["entries"]), 3)
        self.assertNotIn(second["id"], [entry["id"] for entry in history["entries"]])

    def test_restore_moves_head_without_creating_an_auto(self):
        self.record(b"A")
        target = self.record(b"B")
        self.record(b"C", origin="agent")
        result = self.checkpoints.restore(self.main, target["id"])
        self.assertEqual(result["overwrite_files"], ["main.tex"])
        status = self.checkpoints.status(self.main)
        self.assertEqual(status["head_id"], target["id"])
        self.assertEqual(self.checkpoints.record(self.main)["id"], target["id"])
        self.assertEqual(self.checkpoints.status(self.main), status)
        self.assertEqual(self.main.read_bytes(), b"B")

    def test_restore_rejects_bad_paths_and_rolls_back_partial_replace(self):
        for rel in ("", "../escape.tex", r"folder\..\escape.tex", r"C:foo", "file.tex:stream",
                    "CON", "lpt9.tex", "folder/aux.sty", "/absolute.tex", r"\\host\share\x.tex"):
            with self.subTest(rel=rel), self.assertRaises(ValueError):
                validate_rel_path(rel, self.directory)

        other = self.directory / "z.bib"
        other.write_bytes(b"old bib")
        baseline = self.record(b"old tex")
        other.write_bytes(b"new bib")
        self.record(b"new tex", origin="agent")
        self.main.write_bytes(b"unsaved-on-disk edit")
        unrelated = self.directory / "untracked.txt"
        unrelated.write_bytes(b"unrelated")
        status = self.checkpoints.status(self.main)
        preview = self.checkpoints.preview_restore(self.main, baseline["id"])
        self.assertTrue(preview["dirty_current"])
        self.assertEqual(preview["overwrite_files"], ["main.tex", "z.bib"])

        real_replace = os.replace

        def replace(source, target):
            if target == other:
                raise PermissionError("file is locked")
            return real_replace(source, target)

        with patch("server.checkpoints.os.replace", side_effect=replace), patch("server.win_proc.time.sleep"):
            with self.assertRaisesRegex(ValueError, "已完整恢复原状"):
                self.checkpoints.restore(self.main, baseline["id"])

        self.assertEqual(self.main.read_bytes(), b"unsaved-on-disk edit")
        self.assertEqual(other.read_bytes(), b"new bib")
        self.assertEqual(unrelated.read_bytes(), b"unrelated")
        self.assertEqual(list(self.directory.glob(".latex-studio-restore-*.tmp")), [])
        self.assertEqual(self.checkpoints.status(self.main), status)

        blob = self.checkpoints.doc_dir(self.main) / "blobs" / baseline["files"]["z.bib"]
        blob.write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError, "校验失败"):
            self.checkpoints.restore(self.main, baseline["id"])
        self.assertEqual(self.main.read_bytes(), b"unsaved-on-disk edit")

    def test_multifile_checkpoint_diffs_through_model_and_app(self):
        parts = self.directory / "parts"
        parts.mkdir()
        sub = parts / "sub.tex"
        sub.write_bytes(b"Original phrase")
        main = br"\documentclass{article}\begin{document}\input{parts/sub}% \include{ignored}" + b"\n\\end{document}"
        baseline = self.record(main)
        sub.write_bytes(b"Historical phrase")
        agent = self.checkpoints.record(self.main, origin="agent")
        sub.write_bytes(b"Live phrase")
        studio = Studio(self.directory / "data")
        self.addCleanup(studio.close)

        def compile_diff(path, request, publish, *, prepare, **options):
            self.assertEqual(path, self.main)
            source = prepare(self.directory / "diff")
            return publish({"status": "ok", "pass_count": 1, "diagnostics": {}},
                           None, None, source, {}, None)

        with patch.object(studio.compiler, "compile", side_effect=compile_diff), patch("server.differ.kpsewhich", return_value=None):
            _, live = studio.diff("checkpoint:" + baseline["id"], str(self.main))
            _, historical = studio.app_compile(str(self.main), doc_mode="diff",
                                                old_target=f"checkpoint:{baseline['id']}..{agent['id']}")
        live_tex = Path(live["diff_tex_path"]).read_text(encoding="utf-8")
        historical_tex = Path(historical["diff_tex_path"]).read_text(encoding="utf-8")
        self.assertIn(r"\DIFadd{Live}", live_tex)
        self.assertIn(r"\DIFadd{Historical}", historical_tex)
        self.assertIn(r"\DIFdel{Original}", historical_tex)
        self.assertIn(r"% \include{ignored}", historical_tex)
        self.assertNotEqual(live["diff_tex_path"], historical["diff_tex_path"])

    def test_app_restore_waits_for_inflight_build_and_switches_to_normal(self):
        baseline = self.record(b"original")
        self.record(b"edited", origin="agent")
        studio = Studio(self.directory / "data")
        self.addCleanup(studio.close)
        studio.select(self.main, "diff")
        compilation_started = Event()
        release = Event()
        rebuilt = Event()
        self.addCleanup(release.set)

        def inflight(request):
            compilation_started.set()
            release.wait(5)
            self.assertEqual(self.main.read_bytes(), b"edited")

        def compile_normal(path, request, publish, **options):
            self.assertFalse(options["diff"])
            try:
                self.assertEqual(path.read_bytes(), b"original")
                return publish({"status": "ok", "pass_count": 1, "diagnostics": {}},
                               None, None, path, {}, None)
            finally:
                rebuilt.set()

        request = studio.compiler.submit(("inflight",), inflight)
        self.assertTrue(compilation_started.wait(5))
        with patch.object(studio.compiler, "compile", side_effect=compile_normal):
            with ThreadPoolExecutor(max_workers=1) as executor:
                restored = executor.submit(studio.app_checkpoints, "restore", str(self.main), baseline["id"])
                release.set()
                request.final.result(timeout=5)
                _, history = restored.result(timeout=5)
            self.assertTrue(rebuilt.wait(5))
            studio.compiler.wait_idle()
        self.assertEqual(history["head_id"], baseline["id"])
        self.assertEqual(studio.mode, "normal")
        self.assertEqual(self.checkpoints.status(self.main)["checkpoint_count"], 2)

    def test_concurrent_instances_and_retention_order(self):
        baseline = self.record(b"base")
        cases = [self.record(f"agent {i}".encode(), origin="agent") for i in range(26)]
        pre_agent = self.record(b"before editing", origin="pre_agent")
        auto = self.record(b"draft")
        self.main.write_bytes(b"dirty disk")
        self.checkpoints.restore(self.main, pre_agent["id"])
        backup = self.checkpoints.list_entries(self.main)["entries"][0]
        other = Checkpoints(self.directory / "data", min_age_s=0)

        def milestone(i):
            store = self.checkpoints if i % 2 else other
            return store.record(self.main, origin="manual", label=f"milestone {i}")

        with ThreadPoolExecutor(max_workers=2) as executor:
            results = list(executor.map(milestone, range(30)))
        self.assertEqual(len({entry["id"] for entry in results}), 30)
        self.assertEqual(len(self.checkpoints.list_entries(self.main)["entries"]), 60)

        milestone(30)
        ids = {entry["id"] for entry in self.checkpoints.list_entries(self.main)["entries"]}
        self.assertNotIn(auto["id"], ids)
        self.assertIn(backup["id"], ids)
        milestone(31)
        ids = {entry["id"] for entry in self.checkpoints.list_entries(self.main)["entries"]}
        self.assertNotIn(backup["id"], ids)
        self.assertIn(cases[0]["id"], ids)
        milestone(32)
        ids = {entry["id"] for entry in self.checkpoints.list_entries(self.main)["entries"]}
        self.assertNotIn(cases[0]["id"], ids)
        self.assertTrue({baseline["id"], pre_agent["id"], *(entry["id"] for entry in cases[1:])} <= ids)
        self.assertFalse((self.checkpoints.doc_dir(self.main) / "blobs" / auto["source_sha256"]).exists())


class LogTests(TemporaryCase):
    def test_wrapped_windows_paths_and_diagnostics(self):
        path = r"C:\Users\Yi Zhuang\Documents\latex papers\conference submission\sections\long theory.tex"
        wrapped = "(" + path
        log = "\n".join([
            wrapped[:79], wrapped[79:], "! Undefined control sequence.", r"l.42 \badmacro",
            path + ":17: Missing dollar inserted.", r"Overfull \hbox (2.0pt too wide) in paragraph at lines 2--3",
            r"Overfull \hbox (3.25pt too wide) in paragraph at lines 17--19",
            "Package natbib Warning: Citation " + chr(96) + "avila2011' on page 1 undefined on input line 17.",
            "LaTeX Warning: Reference " + chr(96) + "sec:missing' on page 1 undefined on input line 17.", ")",
        ])
        result = parse_log(log, cwd=self.directory)
        self.assertEqual(result["errors"], [
            {"file": path, "line": 42, "message": "Undefined control sequence."},
            {"file": path, "line": 17, "message": "Missing dollar inserted."},
        ])
        self.assertEqual(result["overfull_boxes"], [{"file": path, "line": 17, "line_end": 19, "excess_pt": 3.25}])
        self.assertEqual(result["undefined_citations"], ["avila2011"])
        self.assertEqual(result["undefined_refs"], ["sec:missing"])

    def test_recorder_file_stack_and_bibtex_log(self):
        main = str(self.directory / "main.tex")
        chapter = str(self.directory / "parts" / "included.tex")
        result = parse_log(
            "(./main.tex\n(included.tex\n! First\nl.9 broken\n)\n! Second\nl.11 broken\n)",
            'Warning--I didn\'t find a database entry for "absent"',
            f"PWD {self.directory}\nINPUT ./main.tex\nINPUT ./parts/included.tex",
            self.directory,
        )
        self.assertEqual([entry["file"] for entry in result["errors"]], [chapter, main])
        self.assertEqual(result["undefined_citations"], ["absent"])


class CompilerTests(TemporaryCase):
    def test_aux_lineno_stability(self):
        stable = br"\newlabel{sec:theory}{{1}{2}}"
        a = b"\n".join([stable, br"\@LN{1}{2}", br"\def\@LN{old}", b"lineno-FLM.sty"])
        b = b"\n".join([stable, br"\@LN{5}{8}", br"\def\@LN{new}"])
        self.assertEqual(aux_hash(a), aux_hash(b))
        self.assertNotEqual(aux_hash(a), aux_hash(b.replace(stable, stable + b"x")))

    def test_failed_compile_restores_exact_aux_files(self):
        compiler = Compiler(self.directory)
        self.addCleanup(compiler.close)
        source = self.directory / "main.tex"
        source.write_text("source", encoding="utf-8")
        outputs = {}

        def fake_tool(argv, **_):
            output = Path(next(arg.split("=", 1)[1] for arg in argv if arg.startswith("-output-directory=")))
            for suffix in ("aux", "out", "bbl"):
                path = output / f"studio.{suffix}"
                path.write_bytes(b"truncated")
                outputs[suffix] = path
            (output / "unexpected.aux").write_bytes(b"new")
            (output / "studio.log").write_text("! Compilation failed\nl.3 error", encoding="utf-8")
            return SimpleNamespace(returncode=1, stdout=b"", stderr=b"")

        clean = {"aux": b"clean aux\n", "out": b"clean out\r\n", "bbl": b"clean bbl\n"}

        def prepare(output):
            for suffix, value in clean.items():
                (output / f"studio.{suffix}").write_bytes(value)
            return source

        with (patch("server.compiler.shutil.which", return_value="pdflatex"),
              patch("server.compiler.probe", return_value={}), patch("server.compiler.run_tool", side_effect=fake_tool)):
            request = compiler.submit(1, lambda job: compiler.compile(
                source, job, lambda info, *_: info, use_fmt=False, prepare=prepare))
            result = request.final.result(timeout=5)
        self.assertEqual(result["status"], "error")
        self.assertEqual(result["diagnostics"]["first_error"]["line"], 3)
        self.assertEqual({suffix: path.read_bytes() for suffix, path in outputs.items()}, clean)
        self.assertFalse(outputs["aux"].with_name("unexpected.aux").exists())

    def test_bibliography_hash_includes_bib_and_bst_content(self):
        aux = self.directory / "studio.aux"
        aux.write_bytes(b"\\citation{entry}\n\\bibdata{refs}\n\\bibstyle{custom}")
        bib, bst = self.directory / "refs.bib", self.directory / "custom.bst"
        bib.write_bytes(b"refs")
        bst.write_bytes(b"style")
        first, files = bibliography_key(self.directory, self.directory)
        self.assertEqual(files, [bib, bst])
        bib.write_bytes(b"REFS")
        second, _ = bibliography_key(self.directory, self.directory)
        bst.write_bytes(b"STYLE")
        third, _ = bibliography_key(self.directory, self.directory)
        self.assertEqual(len({first, second, third}), 3)

    def test_latest_wins(self):
        compiler = Compiler(self.directory)
        self.addCleanup(compiler.close)
        started, release = Event(), Event()
        self.addCleanup(release.set)

        def running(request):
            started.set()
            if not release.wait(5):
                raise RuntimeError("Test did not release first build")
            if request.cancel.is_set():
                raise Cancelled("Build superseded")

        first = compiler.submit(1, running)
        self.assertTrue(started.wait(5))
        middle = compiler.submit(2, lambda request: "middle")
        last = compiler.submit(3, lambda request: "latest")
        release.set()
        self.assertEqual(last.final.result(timeout=5), "latest")
        for request in (first, middle):
            with self.assertRaises(Cancelled):
                request.final.result(timeout=5)

    def test_progressive_bibliography_build_publishes_before_final_pass(self):
        compiler = Compiler(self.directory)
        self.addCleanup(compiler.close)
        source = self.directory / "main.tex"
        source.write_text("source", encoding="utf-8")
        (self.directory / "refs.bib").write_text("bibliography", encoding="utf-8")
        bibliography_started, release_bibliography = Event(), Event()
        self.addCleanup(release_bibliography.set)
        calls = []
        success = SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

        def fake_tool(argv, **_):
            if argv[0] == "bibtex":
                calls.append("bibtex")
                bibliography_started.set()
                if not release_bibliography.wait(5):
                    raise RuntimeError("Test did not release BibTeX")
                Path(argv[1]).with_suffix(".bbl").write_bytes(b"clean bibliography")
            else:
                draft = "-draftmode" in argv
                calls.append("draft" if draft else "latex")
                output = Path(next(arg.split("=", 1)[1] for arg in argv if arg.startswith("-output-directory=")))
                (output / "studio.aux").write_bytes(b"\\citation{entry}\n\\bibdata{refs}\n\\bibstyle{plain}")
                if not draft:
                    (output / "studio.pdf").write_bytes(b"fake PDF")
            return success

        def build(job):
            return compiler.compile(source, job, lambda info, *_: info, use_fmt=False)

        with (patch("server.compiler.shutil.which", side_effect=lambda name: name),
              patch("server.compiler.probe", return_value={"draftmode": "-draftmode"}),
              patch("server.compiler.run_tool", side_effect=fake_tool)):
            request = compiler.submit(1, build)
            self.assertEqual(request.first.result(timeout=5)["pass_count"], 1)
            self.assertTrue(bibliography_started.wait(5))
            self.assertFalse(request.final.done())
            release_bibliography.set()
            self.assertEqual(request.final.result(timeout=5)["pass_count"], 3)
            self.assertEqual(compiler.submit(2, build).final.result(timeout=5)["pass_count"], 1)
        self.assertEqual(calls, ["latex", "bibtex", "draft", "latex", "latex"])

    def test_external_process_timeout_and_pipes(self):
        result = run_tool([sys.executable, "-c", "import sys; print(sys.stdin.read() == ''); print('stderr', file=sys.stderr)"])
        self.assertEqual(result.stdout.strip(), b"True")
        self.assertEqual(result.stderr.strip(), b"stderr")
        with self.assertRaises(subprocess.TimeoutExpired):
            run_tool([sys.executable, "-c", "import time; time.sleep(15)"], timeout=0.2)


class DiffTests(unittest.TestCase):
    def test_balanced_prose_math_citations_and_figures(self):
        begin = "\\documentclass{article}\n\\usepackage{natbib,graphicx}\n\\begin{document}\n"
        figure = r"\begin{figure}\includegraphics[width=1cm]{figure}\caption{A {nested} caption}\end{figure}"
        shared = r"The value $Re_c \approx 2040$ follows \citep{avila2011} and \citet{hof2023directed}."
        old = begin + "Old prose.\n" + shared + "\n\\end{document}"
        new = begin + "New passages.\n" + shared + "\n" + figure + "\n\\end{document}"
        result, stats = python_diff(old, new, use_ulem=True)
        self.assertIn(r"\DIFadd{New passages}", result)
        self.assertIn(r"\DIFdel{Old prose}", result)
        self.assertIn(shared, result)
        self.assertIn(figure, result)
        self.assertNotRegex(result, r"\\(?:sout|DIFdel|DIFadd)\{[^}]*\\cite")
        self.assertEqual(result.count("{"), result.count("}"))
        self.assertGreater(stats["insertions"], 0)
        self.assertGreater(stats["deletions"], 0)
        self.assertEqual(len(tokenize(figure)), 1)
        self.assertIn(r"\DIFremoved", python_diff(new, old)[0])


class InsertAnchorTests(TemporaryCase):
    def test_middle_of_single_source_line_with_repeated_clicked_word(self):
        from server.remarks import instrument_tex_with_remarks, plan_insert_at_anchor

        source = self.directory / "main.tex"
        prefix = "\\documentclass{article}\r\n\\begin{document}\r\n"
        first = "The stream crosses the first station before turning sharply near the middle station"
        rest = "and still continues toward the final station at the end of this long paragraph."
        original = prefix + first + " " + rest + "\r\n\\end{document}\r\n"
        source.write_bytes(original.encode())
        index = SyncIndex(source, self.directory)
        index.by_page[1] = [(1, str(source), 3, (10, 40, 500, 12), "h")]
        snapshot = SimpleNamespace(build_id="preview", index=index, inverse=index.inverse)
        studio = Studio(self.directory / "studio")
        self.addCleanup(studio.close)
        with patch.object(studio, "resolve_snapshot", return_value=snapshot):
            _, anchor = studio.app_action("resolve_insert_anchor", tex_path=source, build_id="preview", page=1,
                                          x_bp=150, y_bp=45, clicked_word="station",
                                          context_before="sharply near the middle", context_after="and still continues")
        offset = len(prefix + first)
        self.assertEqual(anchor["inline_char_offset"], offset, anchor)
        self.assertEqual(anchor["line"], 3)
        for kind, payload, inserted in (
            ("inline_math", {"latex": "x^2"}, " $x^2$ "),
            ("cite", {"keys": ["paper"], "command": "citep"}, " \\citep{paper} "),
            ("ref", {"key": "sec:next"}, " \\ref{sec:next} "),
            ("display_math", {"tex": "x^2", "label": "eq:test"},
             "\r\n\\begin{equation}\r\n  x^2\r\n  \\label{eq:test}\r\n\\end{equation}\r\n"),
            ("display_math", {"latex": "x&=1\\label{eq:x}\\\\\r\n  y&=2", "math_env": "align*"},
             "\r\n\\begin{align*}\r\n  x&=1\\label{eq:x}\\\\\r\n  y&=2\r\n\\end{align*}\r\n"),
            ("remark", {"text": "Check the measurement"}, "\r\n% Check the measurement\r\n"),
        ):
            with self.subTest(kind=kind):
                updated = plan_insert_at_anchor(source, source, self.directory, line=anchor["line"],
                                                inline_char_offset=offset - (2 if kind == "remark" else 0),
                                                insert_kind=kind, payload=payload)[source].decode()
                self.assertIn(first + inserted + rest, updated)
                if kind == "remark":
                    rendered, remarks = instrument_tex_with_remarks(updated)
                    self.assertEqual(remarks[0]["line"], 4)
                    self.assertRegex(rendered, r"middle station\r\n[^\r\n]+Check the measurement[^\r\n]+\r\nand still")

    def test_puff_insert_candidates_use_project_files_even_without_inverse_metadata(self):
        puff = Path(r"D:\Projects\Puff")
        if not (puff / "main_v2.tex").is_file():
            self.skipTest("Puff fixture is unavailable")
        original = puff_fingerprint(puff)
        self.addCleanup(lambda: self.assertEqual(puff_fingerprint(puff), original))
        project = self.directory / "puff"
        shutil.copytree(puff, project, ignore=shutil.ignore_patterns(".git"))
        source = project / "main_v2.tex"
        nested = project / "supplement" / "sources"
        nested.mkdir(parents=True)
        (nested / "more.tex").write_text(r"\section{Supplement}\label{sec:more}\addbibresource{more.bib}", encoding="utf-8")
        (nested / "more.bib").write_text("@article{nested,author={Example},year={2026}}", encoding="utf-8")
        build = project / "aux-fixture"
        build.mkdir()
        (build / "doc.aux").write_text(r"\newlabel{fig:setup}{{19}{4}}", encoding="utf-8")
        (build / "chapters").mkdir()
        (build / "chapters" / "supplement.aux").write_text(r"\newlabel{sec:more}{{S1}{9}}", encoding="utf-8")
        snapshot = SimpleNamespace(build_id="preview", index=SimpleNamespace(directory=build),
                                   inverse=lambda *args, **kwargs: {"file": str(source), "line_start": 70})
        studio = Studio(self.directory / "studio")
        self.addCleanup(studio.close)
        studio.select(source, "normal")
        with patch.object(studio, "resolve_snapshot", return_value=snapshot):
            _, anchor = studio.app_action("resolve_insert_anchor", tex_path=source, build_id="preview", page=1,
                                          x_bp=150, y_bp=100)
        self.assertTrue({"avila2011", "nested"} <= {item["key"] for item in anchor["available_cites"]})
        labels = {item["key"]: item for item in anchor["available_labels"]}
        self.assertTrue({"fig:setup", "sec:detection", "sec:more"} <= labels.keys())
        self.assertEqual(labels["fig:setup"]["number"], "19")
        self.assertEqual(labels["sec:more"]["number"], "S1")
        self.assertEqual(studio.state(tex_path=source, override_path=True)["active_doc"]["document_class"], "jfm")

    def test_heading_anchor_covers_full_heading_and_leaves_attached_label_outside(self):
        source = self.directory / "main.tex"
        heading = r"\subsection[Short]{Measured \emph{lifetimes}}"
        source.write_text(heading + r"\label{sec:lifetimes}", encoding="utf-8")
        index = SyncIndex(source, self.directory)
        index.by_page[1] = [(1, str(source), 1, (10, 40, 150, 12), "h")]
        anchor = index.inverse(1, 90, 45, selected_text="lifetimes")
        self.assertEqual(anchor["heading"], {"command": "subsection", "span": [0, len(heading)],
                                             "tex": heading, "body": r"Measured \emph{lifetimes}"})


class PDFTests(TemporaryCase):
    def setUp(self):
        super().setUp()
        self.source = self.directory / "main.tex"
        self.source.write_text("\\documentclass{article}\n\\begin{document}\n"
                               "This \\emph{laminar flow} threshold is~approximately two thousand \\citep{paper}.\n"
                               "\\end{document}\n", encoding="utf-8")
        self.sync = self.directory / "first.synctex.gz"
        make_sync(self.sync)

    def test_keyboard_insert_uses_exact_unicode_caret_and_rejects_stale_source(self):
        before = "\\documentclass{article}\r\n\\begin{document}\r\nCafé alpha"
        original = before + " beta.\r\n\\end{document}\r\n"
        self.source.write_bytes(original.encode("utf-8"))
        digest = hashlib.sha256(self.source.read_bytes()).hexdigest()
        snapshot = SimpleNamespace(inverse=lambda *args: {
            "file": str(self.source), "line_start": 1, "phrase_span": [0, 1],
        })
        studio = Studio(self.directory / "caret_studio")
        self.addCleanup(studio.close)

        with patch.object(studio, "resolve_snapshot", return_value=snapshot), patch.object(studio, "build"):
            _, anchor = studio.app_action(
                "resolve_insert_anchor", tex_path=self.source, build_id="preview", page=1,
                x_bp=100, y_bp=100, file=str(self.source), source_sha256=digest,
                inline_char_offset=len(before),
            )
            self.assertEqual(anchor["line"], 3)
            self.assertEqual(anchor["inline_char_offset"], len(before))
            args = {key: anchor[key] for key in ("file", "line", "inline_char_offset", "source_sha256")}
            insert = dict(tex_path=self.source, insert_kind="inline_math", payload={"latex": "x"}, **args)
            studio.app_action("insert_at_anchor", **insert)
            expected = original.replace("alpha beta", "alpha $x$ beta").encode("utf-8")
            self.assertEqual(self.source.read_bytes(), expected)
            with self.assertRaises(ValueError):
                studio.app_action("insert_at_anchor", **insert)
            self.assertEqual(self.source.read_bytes(), expected)

    def test_direct_edit_exact_span_crlf_and_sha_guard(self):
        workspace = self.directory / "source"
        workspace.mkdir()
        path = workspace / self.source.name
        decoded = (
            "\\documentclass{article}\r\n\\begin{document}\r\n"
            "Caf\u00e9 observers collected measurements under carefully controlled experimental conditions.  "
            "Laminar flow persists.\r\n  Viscous forces dominate.  "
            "Additional observations are available from the independent laboratory archives and supplementary files.\r\n"
            "\\end{document}\r\n"
        )
        path.write_bytes(decoded.encode("utf-8"))
        anchor = SyncIndex(path, self.sync).inverse(
            1, 60, 95, [56, 89, 8, 15], "Laminar flow persists. Viscous forces dominate."
        )
        start, end = anchor["edit_span"]
        self.assertTrue(anchor["editable"])
        self.assertEqual(anchor["tex_snippet"], "Laminar flow persists.\r\n  Viscous forces dominate.")
        self.assertEqual(decoded[start:end], anchor["tex_snippet"])
        self.assertEqual(anchor["source_sha256"], hashlib.sha256(path.read_bytes()).hexdigest())

        sub_anchor = SyncIndex(path, self.sync).inverse(1, 60, 95, [56, 89, 8, 15], "Viscous forces")
        p_start, p_end = sub_anchor["phrase_span"]
        self.assertEqual(sub_anchor["phrase_tex"], "Viscous forces")
        self.assertEqual(decoded[p_start:p_end], "Viscous forces")
        p_bytes = sub_anchor["phrase_byte_span"]
        self.assertGreater(p_bytes[0], p_start)
        self.assertEqual(path.read_bytes()[slice(*p_bytes)], b"Viscous forces")
        from server.synctex_engine import narrow_phrase_span
        sample_sent = "In every case turbulence is confined to a structure about $20d$ long, the length of a puff."
        m_start, m_end = narrow_phrase_span(sample_sent, "about 20d long")
        self.assertEqual(sample_sent[m_start:m_end], "about $20d$ long")

        studio = Studio(self.directory / "data")
        self.addCleanup(studio.close)
        studio.select(path, "normal")
        args = {
            "tex_path": str(path), "target_file": anchor["file"], "source_sha256": anchor["source_sha256"],
            "edit_span": anchor["edit_span"], "original_snippet": anchor["tex_snippet"],
            "replacement": "Flow persists.\n  Viscosity dominates.",
        }
        from server.mcp_server import dispatch
        with patch.object(studio, "build") as build:
            with self.assertRaisesRegex(ValueError, "未能在源码中唯一定位"):
                studio.direct_edit(**{**args, "original_snippet": "Wrong text"})
            studio.direct_edit(**{**args, "replacement": args["original_snippet"]})
            build.assert_not_called()
            rpc_res = dispatch(studio, "tools/call", {"name": "latex_studio_app_direct_edit", "arguments": args})
            self.assertFalse(rpc_res.get("isError"), rpc_res)
            build.assert_called_once_with(path, origin="app", note="直接改稿", wait=False)
            with self.assertRaisesRegex(ValueError, "源码文件已在外部发生变动"):
                studio.direct_edit(**args)
            with self.assertRaisesRegex(ValueError, "只能直接修改主文档目录内"):
                studio.direct_edit(**{**args, "target_file": str(self.source)})

        expected = decoded[:start] + "Flow persists.\r\n  Viscosity dominates." + decoded[end:]
        self.assertEqual(path.read_bytes(), expected.encode("utf-8"))
        self.assertEqual(list(workspace.glob(".latex-studio-edit-*.tmp")), [])
        versions = studio.checkpoints.list_entries(path)["entries"]
        self.assertEqual(len(versions), 2)
        self.assertEqual(versions[0]["label"], "直接修改源码")
        self.assertEqual(versions[0]["kind"], "manual")

    def test_direct_edit_surgical_resolution_all_jfm_cases(self):
        workspace = self.directory / "jfm_paper"
        workspace.mkdir()
        tex_path = workspace / "main_v2.tex"
        tex_source = (
            "% JFM fixture modeled on main_v2.tex\n"
            "\\documentclass[lineno]{jfm}\n"
            "\\usepackage{natbib}\n"
            "\\newcommand{\\Rey}{\\mathit{Re}}\n"
            "\\newcommand{\\note}[1]{{\\color{red}[#1]}}\n"
            "\\newcommand{\\Rec}{\\mbox{\\textit{Re}}_{\\mathrm{c}}}\n"
            "\\newcommand{\\De}{\\mbox{\\textit{De}}}\n"
            "\\newcommand{\\taud}{\\tau_{\\mathrm{d}}}\n"
            "\n"
            "\\title{Sensitivity of the pipe flow transition to weak curvature}\n"
            "\n"
            "\\author{Yi Zhuang\\aff{1},\n"
            "  Vasudevan Mukund\\aff{1}\n"
            "  \\and Bj\\\"orn Hof\\aff{1}\\corresp{\\email{bhof@ista.ac.at}}}\n"
            "\n"
            "\\affiliation{\\aff{1}Institute of Science and Technology Austria}\n"
            "\n"
            "% Padding lines so \\maketitle is >= 9 lines below \\title\n"
            "% padding 2\n"
            "% padding 3\n"
            "\\begin{document}\n"
            "\\maketitle\n"
            "\n"
            "\\begin{abstract}\n"
            "Curvature delays transition. Here we measure puff decay and splitting lifetimes for six curvatures from $10^{-4}$, where the bend is hardly perceptible, to $2.5\\times10^{-3}$. Puffs persist at all curvatures, and lifetimes remain super-exponential.\n"
            "\\end{abstract}\n"
            "\n"
            "\\begin{keywords}\n"
            "transition to turbulence, pipe flow, intermittency\n"
            "\\end{keywords}\n"
            "\n"
            "\\section{Introduction}\\label{sec:intro}\n"
            "\n"
            "The transition from laminar to turbulent flow in a straight pipe is the classic example of a subcritical transition governed by stochastic processes \\citep{avila2011}. Both processes are memoryless, and their characteristic times depend super-exponentially on the Reynolds number $\\Rey$, the decay time increasing and the splitting time decreasing \\citep{hof2008repeller,avila2011}. Sustained turbulence sets in at $\\Rey \\approx 2040$ and $\\delta = d/D \\gtrsim 0.028$. \\citet{hof2023directed} suggested curved pipes as a geometry.\n"
            "\n"
            "\\subsection{Facility}\\label{sec:facility}\n"
            "\n"
            "All measurements were made in a 7\\,m tube.\n"
            "\\end{document}\n"
        )
        tex_path.write_text(tex_source, encoding="utf-8")
        (workspace / "ref.bib").write_text(
            "@article{avila2011,\n"
            "  author = {Avila, K. and Moxey, D. and de Lozar, A. and Hof, B.},\n"
            "  title = {The Onset of Turbulence in Pipe Flow},\n"
            "  year = {2011}\n"
            "}\n"
            "@article{hof2008repeller,\n"
            "  author = {Hof, Bj{\\\"o}rn and de Lozar, Alberto and Westerweel, Jerry},\n"
            "  title = {Repeller or attractor?},\n"
            "  year = {2008}\n"
            "}\n"
            "@article{hof2023directed,\n"
            "  author = {Hof, Bj{\\\"o}rn},\n"
            "  title = {Directed percolation and the transition to turbulence},\n"
            "  year = {2023}\n"
            "}\n",
            encoding="utf-8",
        )
        lines_list = tex_source.splitlines()
        line_maketitle = next(i + 1 for i, ln in enumerate(lines_list) if ln == r"\maketitle")
        line_title = next(i + 1 for i, ln in enumerate(lines_list) if ln.startswith(r"\title{"))
        line_abstract_begin = next(i + 1 for i, ln in enumerate(lines_list) if ln == r"\begin{abstract}")
        line_abstract_body = line_abstract_begin + 1
        line_kw_begin = next(i + 1 for i, ln in enumerate(lines_list) if ln == r"\begin{keywords}")
        line_kw_body = line_kw_begin + 1
        line_intro_sec = next(i + 1 for i, ln in enumerate(lines_list) if ln.startswith(r"\section{Introduction}"))
        line_intro_body = line_intro_sec + 2
        line_fac_sub = next(i + 1 for i, ln in enumerate(lines_list) if ln.startswith(r"\subsection{Facility}"))
        self.assertGreater(abs(line_title - line_maketitle), 8)

        def sp(pt):
            return round(pt * 65536 * 72.27 / 72)

        sync_path = workspace / "studio.synctex.gz"
        sync_rows = [
            "SyncTeX Version:1",
            "Input:1:./main_v2.tex",
            "Magnification:1000", "Unit:1",
            "X Offset:0", "Y Offset:0",
            "Content:", "{1",
            f"(1,{line_maketitle}:{sp(50)},{sp(80)}:{sp(400)},{sp(26)},{sp(4)}",
            f"x1,{line_maketitle}:{sp(80)},{sp(75)}", ")",
            f"(1,{line_maketitle}:{sp(50)},{sp(120)}:{sp(300)},{sp(12)},{sp(2)}",
            f"x1,{line_maketitle}:{sp(80)},{sp(115)}", ")",
            f"(1,{line_abstract_begin}:{sp(50)},{sp(160)}:{sp(80)},{sp(12)},{sp(2)}",
            f"x1,{line_abstract_begin}:{sp(60)},{sp(155)}", ")",
            f"(1,{line_abstract_body}:{sp(50)},{sp(210)}:{sp(400)},{sp(30)},{sp(4)}",
            f"x1,{line_abstract_body}:{sp(80)},{sp(195)}", ")",
            f"(1,{line_kw_begin}:{sp(50)},{sp(260)}:{sp(60)},{sp(12)},{sp(2)}",
            f"x1,{line_kw_begin}:{sp(60)},{sp(255)}", ")",
            f"(1,{line_kw_body}:{sp(120)},{sp(260)}:{sp(230)},{sp(12)},{sp(2)}",
            f"x1,{line_kw_body}:{sp(150)},{sp(255)}", ")",
            f"(1,{line_intro_sec}:{sp(50)},{sp(320)}:{sp(200)},{sp(14)},{sp(2)}",
            f"x1,{line_intro_sec}:{sp(70)},{sp(315)}", ")",
            f"(1,{line_intro_body}:{sp(50)},{sp(420)}:{sp(400)},{sp(60)},{sp(4)}",
            f"x1,{line_intro_body}:{sp(80)},{sp(400)}", ")",
            f"(1,{line_fac_sub}:{sp(50)},{sp(520)}:{sp(200)},{sp(12)},{sp(2)}",
            f"x1,{line_fac_sub}:{sp(70)},{sp(515)}", ")",
            "}1",
        ]
        with gzip.open(sync_path, "wt", encoding="utf-8") as stream:
            stream.write("\n".join(sync_rows))

        index = SyncIndex(tex_path, sync_path, source_root=workspace)

        # Case A: 2-line Title with rect[3] > 22 and \maketitle > 8 lines away
        title_res = index.inverse(1, 80, 75, [50, 54, 400, 30], "Sensitivity of the pipe flow transition to weak\ncurvature")
        self.assertEqual(title_res["phrase_tex"], "Sensitivity of the pipe flow transition to weak curvature")
        self.assertTrue(title_res["direct_editable"])
        self.assertEqual(title_res["direct_edit_reason"], "")
        self.assertFalse(title_res["is_math"])
        self.assertFalse(title_res["is_citation"])

        # Case B: Multi-line \author with \aff{1} and TeX umlaut Bj\"orn Hof
        author_res = index.inverse(1, 80, 115, [50, 108, 100, 12], "Yi Zhuang")
        self.assertEqual(author_res["phrase_tex"], "Yi Zhuang")
        self.assertTrue(author_res["direct_editable"])
        author_aff_res = index.inverse(1, 80, 115, [50, 108, 100, 12], "Yi Zhuang1")
        self.assertEqual(author_aff_res["phrase_tex"], "Yi Zhuang")
        umlaut_res = index.inverse(1, 80, 115, [50, 108, 100, 12], "Björn Hof")
        self.assertEqual(umlaut_res["phrase_tex"], r'Bj\"orn Hof')
        self.assertTrue(umlaut_res["direct_editable"])

        # Case C: Formula $2.5\times10^{-3}$ beats $10^{-4}$ in same sentence + exposes math metadata & macros
        for formula_query in ("2.5 × 10−3", "2.5 × 10⁻³", "2.5×10-3"):
            with self.subTest(formula_query=formula_query):
                f_res = index.inverse(1, 80, 195, [50, 185, 60, 12], formula_query)
                self.assertEqual(f_res["phrase_tex"], r"$2.5\times10^{-3}$")
                self.assertTrue(f_res["direct_editable"])
                self.assertTrue(f_res["is_math"])
                self.assertEqual(f_res["math_delim"], ["$", "$"])
                self.assertEqual(f_res["math_inner"], r"2.5\times10^{-3}")
                self.assertIn(r"\Rey", f_res["math_macros"])
                self.assertIn(r"\Rec", f_res["math_macros"])
                self.assertIn(r"\taud", f_res["math_macros"])
                self.assertEqual(f_res["math_macros"][r"\note"], {"body": r"{\color{red}[#1]}", "args": 1})

        # Macro-bearing math matching: \Rey \approx 2040 and \delta = d/D \gtrsim 0.028
        re_res = index.inverse(1, 80, 400, [50, 390, 60, 12], "Re ≈ 2040")
        self.assertEqual(re_res["phrase_tex"], r"$\Rey \approx 2040$")
        self.assertTrue(re_res["is_math"])
        delta_res = index.inverse(1, 80, 400, [50, 390, 90, 12], "δ = d/D ≳ 0.028")
        self.assertEqual(delta_res["phrase_tex"], r"$\delta = d/D \gtrsim 0.028$")
        self.assertTrue(delta_res["is_math"])

        # Case D: Class-generated boilerplate label vs editable keywords content
        kw_label = index.inverse(1, 60, 255, [50, 248, 60, 12], "Key words:")
        self.assertFalse(kw_label["direct_editable"])
        self.assertIn("模板自动生成", kw_label["direct_edit_reason"])
        abs_label = index.inverse(1, 60, 155, [50, 148, 60, 12], "Abstract")
        self.assertFalse(abs_label["direct_editable"])
        kw_body = index.inverse(1, 150, 255, [120, 248, 200, 12], "transition to turbulence, pipe flow")
        self.assertEqual(kw_body["phrase_tex"], "transition to turbulence, pipe flow")
        self.assertTrue(kw_body["direct_editable"])

        # Case E: Citations (Avila et al. 2011) and Hof (2023) narrow to exact \cite* command
        cite_p = index.inverse(1, 80, 400, [50, 390, 90, 12], "(Avila et al. 2011)")
        self.assertEqual(cite_p["phrase_tex"], r"\citep{avila2011}")
        self.assertTrue(cite_p["direct_editable"])
        self.assertTrue(cite_p["is_citation"])
        self.assertEqual(cite_p["cite_cmd"], "citep")
        self.assertEqual(cite_p["cite_keys"], ["avila2011"])
        self.assertEqual(cite_p["available_cites"][0]["key"], "avila2011")
        self.assertEqual(cite_p["available_cites"][0]["label"], "Avila et al. (2011)")

        cite_t = index.inverse(1, 80, 400, [50, 390, 90, 12], "Hof (2023)")
        self.assertEqual(cite_t["phrase_tex"], r"\citet{hof2023directed}")
        self.assertTrue(cite_t["is_citation"])
        self.assertEqual(cite_t["cite_cmd"], "citet")
        self.assertEqual(cite_t["cite_keys"], ["hof2023directed"])

        # Case F: Multi-line wrapped body selection with rect[3] = 28 & PDF line-break hyphenation
        wrap_res = index.inverse(
            1, 80, 400, [50, 390, 300, 28],
            "characteristic times depend super-\nexponentially on the Reynolds number",
        )
        self.assertEqual(wrap_res["phrase_tex"], "characteristic times depend super-exponentially on the Reynolds number")
        self.assertTrue(wrap_res["direct_editable"])
        hyph_res = index.inverse(
            1, 80, 400, [50, 390, 300, 28],
            "transition from laminar to turbu-\nlent flow in a straight pipe",
        )
        self.assertEqual(hyph_res["phrase_tex"], "transition from laminar to turbulent flow in a straight pipe")

        # Case G: Section & Subsection headings strip PDF numbers and preserve \section{...}\label{...}
        sec_res = index.inverse(1, 70, 315, [50, 306, 120, 14], "1. Introduction")
        self.assertEqual(sec_res["phrase_tex"], "Introduction")
        self.assertTrue(sec_res["direct_editable"])
        sub_res = index.inverse(1, 70, 515, [50, 508, 120, 12], "2.1. Facility")
        self.assertEqual(sub_res["phrase_tex"], "Facility")
        self.assertTrue(sub_res["direct_editable"])

    def test_direct_edit_mid_paragraph_note_figure_caption_and_table_cells(self):
        workspace = self.directory / "jfm_floats"
        workspace.mkdir()
        tex_path = workspace / "main_v2.tex"
        tex_source = (
            "\\documentclass[lineno]{jfm}\n"
            "\\newcommand{\\note}[1]{{\\color{red}[#1]}}\n"
            "\\newcommand{\\Rey}{Re}\n"
            "\\begin{document}\n"
            "For each curvature the tube was bent against a machined guide wall; $\\delta = d/D$ is therefore set by the machining of the wall. "
            "\\note{Length of the curved section for each $\\delta$ (for $\\delta$-25 the circumference is 5\\,m, so it must be shorter than the tube) "
            "and the arc length between the start of the curvature and the trigger.} "
            "Because the puff statistics are the only quantity compared between curvatures, the tube, the pump, the detectors and the trigger are identical throughout.\n"
            "\n"
            "\\begin{figure}\n"
            "  \\centering\n"
            "  \\includegraphics[width=0.7\\textwidth]{Setup-schematic_v2}\n"
            "  \\caption{Schematic of the facility. The test section is a circular arc of radius $R$ formed by a machined guide wall; the perturbation pin and detectors all lie within the curved section.}\n"
            "  \\label{fig:setup}\n"
            "\\end{figure}\n"
            "\n"
            "\\begin{table}\n"
            "  \\begin{center}\n"
            "  \\begin{tabular}{lccccc}\n"
            "    $\\delta \\times 10^{4}$ & $\\Rey$ & $N$ at $250d$ / $625d$ / $1000d$ & survival $250d\\to625d$ & survival $625d\\to1000d$ & difference \\\\[3pt]\n"
            "    2    & 2035 & 285 / 208 / 153 & $0.730 \\pm 0.026$ & $0.736 \\pm 0.031$ & $0.1\\sigma$ \\\\\n"
            "    12.5 & 2170 & 377 / 276 / 208 & $0.732 \\pm 0.023$ & $0.754 \\pm 0.026$ & $0.6\\sigma$ \\\\\n"
            "  \\end{tabular}\n"
            "  \\caption{Test of memoryless decay. Number of puffs passing three detectors at $250d$, $625d$ and $1000d$.}\n"
            "  \\label{tab:memory}\n"
            "  \\end{center}\n"
            "\\end{table}\n"
            "\\end{document}\n"
        )
        tex_path.write_text(tex_source, encoding="utf-8")
        lines_list = tex_source.splitlines()
        line_note_para = next(i + 1 for i, ln in enumerate(lines_list) if r"\note{Length of the curved section" in ln)
        line_fig_cap = next(i + 1 for i, ln in enumerate(lines_list) if r"\caption{Schematic of the facility." in ln)
        line_tbl_row = next(i + 1 for i, ln in enumerate(lines_list) if "2035 & 285" in ln)
        line_tbl_cap = next(i + 1 for i, ln in enumerate(lines_list) if r"\caption{Test of memoryless decay." in ln)

        def sp(pt):
            return round(pt * 65536 * 72.27 / 72)

        sync_path = workspace / "studio.synctex.gz"
        sync_rows = [
            "SyncTeX Version:1",
            "Input:1:./main_v2.tex",
            "Magnification:1000", "Unit:1",
            "X Offset:0", "Y Offset:0",
            "Content:", "{1",
            f"(1,{line_note_para}:{sp(50)},{sp(120)}:{sp(400)},{sp(40)},{sp(4)}",
            f"x1,{line_note_para}:{sp(80)},{sp(105)}", ")",
            f"(1,{line_fig_cap}:{sp(50)},{sp(220)}:{sp(400)},{sp(30)},{sp(4)}",
            f"x1,{line_fig_cap}:{sp(80)},{sp(205)}", ")",
            f"(1,{line_tbl_row}:{sp(50)},{sp(320)}:{sp(400)},{sp(30)},{sp(4)}",
            f"x1,{line_tbl_row}:{sp(80)},{sp(305)}", ")",
            f"(1,{line_tbl_cap}:{sp(50)},{sp(380)}:{sp(400)},{sp(20)},{sp(4)}",
            f"x1,{line_tbl_cap}:{sp(80)},{sp(370)}", ")",
            "}1",
        ]
        with gzip.open(sync_path, "wt", encoding="utf-8") as stream:
            stream.write("\n".join(sync_rows))

        index = SyncIndex(tex_path, sync_path, source_root=workspace)

        # 1. Screenshot 6: partial drag inside mid-paragraph \note{...} stays inside \note{...}
        note_res = index.inverse(1, 80, 105, [50, 95, 110, 12], "gth between the")
        self.assertEqual(note_res["phrase_tex"], "length between the")
        self.assertLess(len(note_res["phrase_tex"]), 30)
        self.assertTrue(note_res["direct_editable"])

        note_end_partial = index.inverse(1, 80, 105, [50, 95, 110, 12], "between the sta")
        self.assertEqual(note_end_partial["phrase_tex"], "between the start")
        self.assertTrue(note_end_partial["direct_editable"])

        # 2. Screenshot 7: Figure \caption{...} unwraps out of \begin{figure}...\end{figure}
        for cap_query in ("Schematic of the facility.", "Figure 1: Schematic of the facility.", "Figure 1. Schematic of the facility."):
            with self.subTest(cap_query=cap_query):
                fig_res = index.inverse(1, 80, 205, [50, 195, 180, 12], cap_query)
                self.assertEqual(fig_res["phrase_tex"], "Schematic of the facility.")
                self.assertTrue(fig_res["direct_editable"])

        # 3. Table cells & table caption never cross '&' or '\\'
        tbl_int = index.inverse(1, 80, 305, [50, 295, 40, 12], "2035")
        self.assertEqual(tbl_int["phrase_tex"], "2035")
        self.assertTrue(tbl_int["direct_editable"])

        tbl_math = index.inverse(1, 80, 305, [50, 295, 80, 12], "0.730 ± 0.026")
        self.assertEqual(tbl_math["phrase_tex"], r"$0.730 \pm 0.026$")
        self.assertTrue(tbl_math["is_math"])
        self.assertEqual(tbl_math["math_inner"], r"0.730 \pm 0.026")

        tbl_cap = index.inverse(1, 80, 370, [50, 360, 180, 12], "Table 1: Test of memoryless decay.")
        self.assertEqual(tbl_cap["phrase_tex"], "Test of memoryless decay.")
        self.assertTrue(tbl_cap["direct_editable"])

        # Cross-cell selection must never slice across '&'
        cross_cell = index.inverse(1, 80, 305, [50, 295, 120, 12], "2035 285")
        self.assertNotEqual(cross_cell["phrase_tex"], "2035 & 285")

    def test_conversation_uuid_meta_resolves_workspace_with_strict_isolation(self):
        from contextlib import closing
        import sqlite3
        from server.mcp_server import dispatch
        from server.projects import resolve_conversation_workspace

        agy_dir = self.directory / "agy_conv"
        agy_dir.mkdir()
        proj = self.directory / "ConvPaper"
        proj.mkdir()
        main_tex = proj / "main_v2.tex"
        main_tex.write_text(r"\documentclass{article}\begin{document}Hi\end{document}", encoding="utf-8")
        studio = Studio(self.directory / "studio_data")
        self.addCleanup(studio.close)
        studio.workspace = ROOT
        studio.projects.write_manifest(proj, main_tex, project_name="ConvPaper", target_journal="JFM")

        conv_uuid = "11111111-2222-3333-4444-555555555555"
        other_uuid = "99999999-8888-7777-6666-555555555555"
        db_path = agy_dir / "conversation_summaries.db"
        with closing(sqlite3.connect(db_path)) as conn:
            with conn:
                conn.execute(
                    "CREATE TABLE conversation_summaries ("
                    "conversation_id TEXT PRIMARY KEY, workspace_uris TEXT NOT NULL)"
                )
                conn.execute(
                    "INSERT INTO conversation_summaries VALUES (?, ?)",
                    (conv_uuid, json.dumps([proj.resolve().as_uri()])),
                )

        self.assertEqual(resolve_conversation_workspace(conv_uuid, agy_dir=agy_dir), proj.resolve())
        self.assertIsNone(resolve_conversation_workspace(other_uuid, agy_dir=agy_dir))
        self.assertIsNone(resolve_conversation_workspace("not-a-uuid", agy_dir=agy_dir))

        with patch.dict(os.environ, {"ANTIGRAVITY_DATA_DIR": str(agy_dir)}):
            # Exact conversation UUID in nested _meta resolves ConvPaper automatically
            res_state = dispatch(studio, "tools/call", {
                "name": "latex_studio_app_get_state",
                "arguments": {"isolated": True},
                "_meta": {"antigravity": {"conversationId": conv_uuid}},
            })
            self.assertFalse(res_state.get("isError"), res_state)
            st = res_state["structuredContent"]
            self.assertEqual(st["workspace_dir"], str(proj.resolve()))
            self.assertEqual(st["active_doc"]["tex_path"], str(main_tex.resolve()))

            # Missing or unknown UUID must NEVER guess globally most-recent workspace
            res_unbound = dispatch(studio, "tools/call", {
                "name": "latex_studio_app_get_state",
                "arguments": {"isolated": True},
                "_meta": {"conversationId": other_uuid},
            })
            unbound_st = res_unbound["structuredContent"]
            self.assertIsNone(unbound_st["workspace_dir"])
            self.assertIsNone(unbound_st["active_doc"])

            # latex_studio_app_project also accepts _meta cleanly
            res_list = dispatch(studio, "tools/call", {
                "name": "latex_studio_app_project",
                "arguments": {"action": "list"},
                "_meta": {"conversation_id": conv_uuid},
            })
            self.assertFalse(res_list.get("isError"), res_list)
            self.assertIn("agy_projects", res_list["structuredContent"])

    def test_cross_ref_indexing_style_context_and_mixed_prose_metadata(self):
        workspace = self.directory / "jfm_refs"
        workspace.mkdir()
        tex_path = workspace / "main_v2.tex"
        tex_source = (
            "\\documentclass[lineno]{jfm}\n"
            "\\usepackage{natbib}\n"
            "\\newcommand{\\note}[1]{{\\color{red}[#1]}}\n"
            "\\newcommand{\\Rec}{\\mbox{\\textit{Re}}_{\\mathrm{c}}}\n"
            "\\begin{document}\n"
            "\\section{Introduction}\\label{sec:intro}\n"
            "For each curvature the tube was bent against a machined guide wall (figure~\\ref{fig:setup}, table~\\ref{tab:fits}); "
            "see also equation~(\\ref{eq:lifetime}) and \\S\\ref{sec:intro}. "
            "\\note{Length of the curved section for each $\\delta$ (for $\\delta$-25 the circumference is 5\\,m) and the trigger.}\n"
            "They lie to the \\emph{left} of the curve and \\textbf{\\textcolor{red}{highlighted}} here.\n"
            "\\begin{figure}\n"
            "  \\caption{Schematic of the facility.}\n"
            "  \\label{fig:setup}\n"
            "\\end{figure}\n"
            "\\begin{table}\n"
            "  \\caption{Curvatures tested.}\n"
            "  \\label{tab:fits}\n"
            "\\end{table}\n"
            "\\begin{equation}\n"
            "  1 - P = \\exp(-t/\\tau)\n"
            "  \\label{eq:lifetime}\n"
            "\\end{equation}\n"
            "\\end{document}\n"
        )
        tex_path.write_text(tex_source, encoding="utf-8")
        (workspace / "ref.bib").write_text(
            "@article{avila2011, author={Avila, K. and Hof, B.}, title={Onset}, year={2011}}\n",
            encoding="utf-8",
        )
        # Write hyperref-style 5-brace .aux file in snapshot directory
        snap_dir = self.directory / "snap_aux"
        snap_dir.mkdir()
        (snap_dir / "doc.aux").write_text(
            "\\newlabel{sec:intro}{{1}{1}{Introduction}{section.1}{}}\n"
            "\\newlabel{fig:setup}{{1}{3}{Schematic of the facility.}{figure.1}{}}\n"
            "\\newlabel{tab:fits}{{2}{5}{Curvatures tested.}{table.2}{}}\n"
            "\\newlabel{eq:lifetime}{{2.1}{4}{}{equation.2.1}{}}\n",
            encoding="utf-8",
        )

        lines_list = tex_source.splitlines()
        line_refs = next(i + 1 for i, ln in enumerate(lines_list) if "figure~\\ref{fig:setup}" in ln)
        line_styles = next(i + 1 for i, ln in enumerate(lines_list) if "\\emph{left}" in ln)

        def sp(pt):
            return round(pt * 65536 * 72.27 / 72)

        sync_path = snap_dir / "doc.synctex.gz"
        sync_rows = [
            "SyncTeX Version:1",
            f"Input:1:{tex_path}",
            "Magnification:1000", "Unit:1",
            "X Offset:0", "Y Offset:0",
            "Content:", "{1",
            f"(1,{line_refs}:{sp(50)},{sp(120)}:{sp(400)},{sp(30)},{sp(4)}",
            f"x1,{line_refs}:{sp(80)},{sp(105)}", ")",
            f"(1,{line_styles}:{sp(50)},{sp(200)}:{sp(400)},{sp(20)},{sp(4)}",
            f"x1,{line_styles}:{sp(80)},{sp(190)}", ")",
            "}1",
        ]
        with gzip.open(sync_path, "wt", encoding="utf-8") as stream:
            stream.write("\n".join(sync_rows))

        index = SyncIndex(tex_path, sync_path, source_root=workspace)

        # 1. Screenshot 3: (figure 1, table 2) -> exact compound cross-ref, zero truncation
        ref_res = index.inverse(1, 80, 105, [50, 95, 130, 12], "(figure 1, table 2)")
        self.assertEqual(ref_res["phrase_tex"], r"figure~\ref{fig:setup}, table~\ref{tab:fits}")
        self.assertTrue(ref_res["is_cross_ref"])
        self.assertTrue(ref_res["direct_editable"])
        self.assertEqual(len(ref_res["ref_items"]), 2)
        self.assertEqual(ref_res["ref_items"][0]["key"], "fig:setup")
        self.assertEqual(ref_res["ref_items"][0]["number"], "1")
        self.assertEqual(ref_res["ref_items"][0]["target_page"], 3)
        self.assertEqual(ref_res["ref_items"][0]["category"], "fig")
        self.assertEqual(ref_res["ref_items"][1]["key"], "tab:fits")
        self.assertEqual(ref_res["ref_items"][1]["number"], "2")
        self.assertEqual(ref_res["ref_items"][1]["target_page"], 5)
        self.assertEqual(ref_res["ref_items"][1]["category"], "tab")
        avail_keys = [item["key"] for item in ref_res["available_labels"]]
        self.assertEqual(avail_keys, ["fig:setup", "tab:fits", "eq:lifetime", "sec:intro"])

        # 2. Style context on \emph{left}, nested \textbf{\textcolor{red}{highlighted}}, and \note{...}
        emph_res = index.inverse(1, 80, 190, [50, 180, 50, 12], "left")
        self.assertEqual(emph_res["phrase_tex"], "left")
        self.assertTrue(emph_res["style_context"]["italic"])
        self.assertEqual(emph_res["style_context"]["italic_cmd"], "emph")
        self.assertEqual(emph_res["style_context"]["outer_tex"], r"\emph{left}")
        self.assertFalse(emph_res["style_context"]["bold"])
        # Plain prose selections (no existing math/cite/ref) must still expose macros, cites, and labels for +公式 / +引用
        self.assertIn(r"\Rec", emph_res["math_macros"])
        self.assertEqual(emph_res["available_cites"][0]["key"], "avila2011")
        self.assertEqual(
            [item["key"] for item in emph_res["available_labels"]],
            ["fig:setup", "tab:fits", "eq:lifetime", "sec:intro"],
        )

        nested_res = index.inverse(1, 80, 190, [120, 180, 80, 12], "highlighted")
        self.assertEqual(nested_res["phrase_tex"], "highlighted")
        self.assertTrue(nested_res["style_context"]["bold"])
        self.assertEqual(nested_res["style_context"]["color"], "red")
        self.assertEqual(nested_res["style_context"]["color_syntax"], "textcolor")
        self.assertEqual(nested_res["style_context"]["outer_tex"], r"\textbf{\textcolor{red}{highlighted}}")

        note_res = index.inverse(
            1, 80, 105, [50, 95, 320, 26],
            "[Length of the curved section for each δ (for δ-25 the circumference is 5 m) and the trigger.]",
        )
        self.assertEqual(
            note_res["phrase_tex"],
            r"Length of the curved section for each $\delta$ (for $\delta$-25 the circumference is 5\,m) and the trigger.",
        )
        self.assertTrue(note_res["style_context"]["is_note"])
        self.assertTrue(note_res["style_context"]["outer_tex"].startswith(r"\note{"))
        self.assertIn(r"\Rec", note_res["math_macros"])
        self.assertEqual(note_res["available_cites"][0]["key"], "avila2011")
        self.assertEqual(len(note_res["available_labels"]), 4)

    def test_slice_focused_tex_span_preserves_short_leading_sentence_with_long_neighbor(self):
        from server.synctex_engine import slice_focused_tex_span

        para = (
            "For curvatures below 0.01 this question is open. "
            "The only study of this range is a linear stability analysis \\citep{lupi2024modal}, "
            "which places the instability of the laminar flow far above the Reynolds numbers at "
            "which turbulence is observed; neither the existence of puffs, nor their lifetimes, "
            "nor the critical point have been measured. "
            "If curvature merely delayed the transition, decay and splitting would both become less "
            "likely at a given $\\Rey$, the critical point would move to higher $\\Rey$, and its time "
            "scale would remain what it is in a straight pipe. "
            "The classical laminar results suggest that even this should be a small effect."
        )
        full_text = "\\documentclass{article}\n\\begin{document}\n" + para + "\n\\end{document}\n"
        offsets = [0] + [i + 1 for i, ch in enumerate(full_text) if ch == "\n"]
        selected = (
            "For curvatures below 0.01 this question is open. "
            "The only study of this range is a linear stability analysis (Lupi et al. 2024), "
            "which places the instability of the laminar flow far above the Reynolds numbers at "
            "which turbulence is observed; neither the existence of puffs, nor"
        )
        snippet, _, _, s, e = slice_focused_tex_span(full_text, offsets, 3, 3, selected)
        self.assertTrue(snippet.startswith("For curvatures below 0.01 this question is open."), snippet)
        self.assertIn(r"\citep{lupi2024modal}", snippet)
        self.assertIn("neither the existence of puffs", snippet)
        self.assertNotIn("classical laminar results", snippet)
        self.assertEqual(full_text[s:e], snippet)

    def test_direct_edit_auto_injects_ulem_and_xcolor_preserving_offsets(self):
        workspace = self.directory / "pkg_inject"
        workspace.mkdir()
        main = workspace / "paper.tex"
        original_content = (
            "\\documentclass{article}\r\n"
            "\\begin{document}\r\n"
            "First sentence. Target phrase here. Tail.\r\n"
            "\\end{document}\r\n"
        )
        main.write_bytes(original_content.encode("utf-8"))
        studio = Studio(self.directory / "pkg_data")
        self.addCleanup(studio.close)
        studio.select(main, "normal")
        target = "Target phrase"
        pos = original_content.index(target)
        sha = hashlib.sha256(main.read_bytes()).hexdigest()
        with patch.object(studio, "build") as build:
            studio.direct_edit(
                tex_path=str(main), target_file=str(main), source_sha256=sha,
                edit_span=[pos, pos + len(target)], original_snippet=target,
                replacement=r"\textcolor{red}{\sout{Target phrase}}",
            )
        build.assert_called_once()
        updated = main.read_bytes().decode("utf-8")
        self.assertNotIn(r"\IfFileExists{ulem.sty}", updated)
        self.assertIn(r"\providecommand{\sout}[1]", updated)
        self.assertIn("\\usepackage{xcolor}\r\n", updated)
        self.assertLess(updated.index(r"\providecommand{\sout}[1]"), updated.index(r"\begin{document}"))
        self.assertIn(r"First sentence. \textcolor{red}{\sout{Target phrase}} here. Tail.", updated)

        # Second \sout edit must NOT duplicate \providecommand{\sout}
        sha2 = hashlib.sha256(main.read_bytes()).hexdigest()
        pos2 = updated.index("Tail")
        with patch.object(studio, "build"):
            studio.direct_edit(
                tex_path=str(main), target_file=str(main), source_sha256=sha2,
                edit_span=[pos2, pos2 + 4], original_snippet="Tail",
                replacement=r"\sout{Tail}",
            )
        updated2 = main.read_bytes().decode("utf-8")
        self.assertEqual(updated2.count(r"\providecommand{\sout}[1]"), 1)
        self.assertEqual(updated2.count(r"\usepackage{xcolor}"), 1)

    def test_detect_active_agy_workspace_auto_mounts_bound_and_keeps_unbound_clean(self):
        from contextlib import closing
        import sqlite3
        from server.projects import detect_active_agy_workspace

        agy_dir = self.directory / "active_agy"
        agy_dir.mkdir()
        puff = self.directory / "Puff"
        puff.mkdir()
        puff_main = puff / "main_v2.tex"
        puff_main.write_text(r"\documentclass{article}\begin{document}Puff\end{document}", encoding="utf-8")
        esp32 = self.directory / "ESP32"
        esp32.mkdir()

        studio = Studio(self.directory / "active_studio_data", allow_active_detect=True)
        self.addCleanup(studio.close)
        studio.workspace = ROOT
        studio.projects.write_manifest(puff, puff_main, project_name="Puff", target_journal="JFM")

        db_path = agy_dir / "conversation_summaries.db"
        with closing(sqlite3.connect(db_path)) as conn:
            with conn:
                conn.execute(
                    "CREATE TABLE conversation_summaries ("
                    "conversation_id TEXT PRIMARY KEY, workspace_uris TEXT NOT NULL, "
                    "last_modified_time TEXT NOT NULL, parent_conversation_id TEXT NOT NULL DEFAULT '', "
                    "nesting_depth INTEGER NOT NULL DEFAULT 0, source TEXT NOT NULL DEFAULT '')"
                )
                conn.executemany(
                    "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?, ?, ?)",
                    [
                        ("top-older", json.dumps([esp32.resolve().as_uri()]), "2026-12-01 01:00:00+00:00", "", 0, ""),
                        ("top-puff", json.dumps([puff.resolve().as_uri()]), "2026-12-02 05:25:00+00:00", "", 0, ""),
                        # Newer subagent child conversation pointing to ESP32 must be ignored!
                        ("sub-child", json.dumps([esp32.resolve().as_uri()]), "2026-12-02 06:00:00+00:00", "top-puff", 1, ""),
                    ],
                )

        self.assertEqual(detect_active_agy_workspace(agy_dir=agy_dir, check_foreground=False), puff.resolve())

        with patch("server.mcp_server.detect_active_agy_workspace", return_value=puff.resolve()):
            with patch.object(studio, "ensure") as ensure:
                _, opened = studio.open(compile_if_needed=True)
            self.assertEqual(opened["workspace_dir"], str(puff.resolve()))
            self.assertEqual(opened["active_doc"]["tex_path"], str(puff_main.resolve()))
            ensure.assert_called_once_with(puff_main.resolve(), True, None)

            # Isolated state after server restart triggers initial background compile when no snapshot exists
            with patch.object(studio, "build") as bg_build:
                st = studio.state(isolated=True)
            self.assertEqual(st["workspace_dir"], str(puff.resolve()))
            self.assertEqual(st["active_doc"]["tex_path"], str(puff_main.resolve()))
            bg_build.assert_called_once_with(puff_main.resolve(), activate=False, background=True, origin="auto")

        # When active session is an unbound non-LaTeX project (ESP32), Studio stays cleanly unbound
        studio2 = Studio(self.directory / "active_studio_data_2", allow_active_detect=True)
        self.addCleanup(studio2.close)
        studio2.workspace = ROOT
        with patch("server.mcp_server.detect_active_agy_workspace", return_value=esp32.resolve()):
            _, opened_esp = studio2.open(compile_if_needed=False)
            self.assertEqual(opened_esp["workspace_dir"], str(esp32.resolve()))
            self.assertIsNone(opened_esp["active_doc"])
            self.assertFalse(opened_esp["has_project_file"])
            self.assertEqual(opened_esp["projects"], [])

    def test_log_parser_denoises_infwarerr_and_classifies_warnings(self):
        project_dir = self.directory / "Paper"
        project_dir.mkdir()
        main = str(project_dir / "main_v2.tex")
        ext_sty = str(self.directory / "miktex" / "tex" / "latex" / "tools" / "array.sty")
        log = "\n".join([
            f"({main}",
            f"({ext_sty}",
            "Package: infwarerr 2019/12/03 v1.5 Providing info/warning/error messages (HO)",
            r"LaTeX Warning: Command \@xhline has changed.",
            ")",
            "Package xcolor Warning: Incompatible color definition on input line 49.",
            "Package xcolor Warning: Incompatible color definition on input line 116.",
            "pdfTeX warning (ext4): destination with the same identifier (name{equation.1}) has been already used",
            "pdfTeX warning (ext4): destination with the same identifier (name{equation.1}) has been already used",
            "LaTeX Warning: Float too large for page by 14pt on input line 90.",
            ")",
        ])
        parsed = parse_log(log, cwd=project_dir, main_file=main)
        warns = parsed["warnings"]
        # infwarerr must be completely ignored!
        self.assertFalse(any("infwarerr" in w["message"] for w in warns))
        by_fix = {(w["fix_kind"], w["auto_fix_id"]): w for w in warns}
        # Deduplicated auto fixes
        self.assertEqual(sum(1 for w in warns if w["auto_fix_id"] == "xcolor_colormodel"), 1)
        self.assertEqual(sum(1 for w in warns if w["auto_fix_id"] == "hyperref_hypertexnames"), 1)
        self.assertIn(("auto", "xcolor_colormodel"), by_fix)
        self.assertIn(("auto", "hyperref_hypertexnames"), by_fix)
        # External .sty warning is readonly_notice
        readonly = [w for w in warns if w["fix_kind"] == "readonly_notice"]
        self.assertEqual(len(readonly), 1)
        self.assertIn("@xhline", readonly[0]["message"])
        # In-project warning is agent-actionable
        agent_w = [w for w in warns if w["fix_kind"] == "agent"]
        self.assertEqual(len(agent_w), 1)
        self.assertEqual(agent_w[0]["line"], 90)

    def test_native_proofreader_cache_local_checks_and_publish_flow(self):
        from server.mcp_server import dispatch

        # Verify ZERO external API keys or external LLM URLs in server/proofreader.py
        pr_src = (ROOT / "server" / "proofreader.py").read_text(encoding="utf-8")
        for forbidden in ("GEMINI_API_KEY", "DEEPSEEK_API_KEY", "generativelanguage.googleapis.com", "api.deepseek.com", "urllib"):
            self.assertNotIn(forbidden, pr_src)

        workspace = self.directory / "proof_paper"
        workspace.mkdir()
        main = workspace / "main_v2.tex"
        main.write_text(
            "\\documentclass{article}\n"
            "\\title{Sensitivity of the pipe flow transition}\n"
            "\\begin{document}\n"
            "\\begin{abstract}\n"
            "The resulting supercritical one transition is found only for strong curvature.\n"
            "\\end{abstract}\n"
            "\n"
            "In this study the the flow shows a interesting 20% increase with a uniform profile.\n"
            "\n"
            "\\begin{equation}\n"
            "  x = y + z\n"
            "\\end{equation}\n"
            "\\end{document}\n",
            encoding="utf-8",
        )
        studio = Studio(self.directory / "proof_data")
        self.addCleanup(studio.close)
        studio.select(main, "normal")

        # 1. App read before subagent run returns uncached_count > 0 + instant local regex findings
        res_app = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_proofread",
            "arguments": {"tex_path": str(main)},
        })
        self.assertFalse(res_app.get("isError"), res_app)
        st = res_app["structuredContent"]
        self.assertEqual(st["status"], "ok")
        self.assertGreaterEqual(st["uncached_count"], 3)
        self.assertEqual(st["cached_chunks"], 0)
        local_originals = {it["original"] for it in st["issues"]}
        self.assertIn("the the", local_originals)
        self.assertIn("20%", local_originals)
        self.assertIn("a interesting", local_originals)
        self.assertNotIn("a uniform", local_originals)

        # 2. Subagent calls latex_get_proofread_chunks -> model-visible content[0].text has numbered chunks (< 42 KB)
        res_chunks = dispatch(studio, "tools/call", {
            "name": "latex_get_proofread_chunks",
            "arguments": {"tex_path": str(main)},
        })
        self.assertFalse(res_chunks.get("isError"), res_chunks)
        model_text = res_chunks["content"][0]["text"]
        self.assertLess(len(model_text.encode("utf-8")), 42_000)
        self.assertIn("[c0 |", model_text)
        self.assertIn("supercritical one transition", model_text)
        self.assertNotIn("x = y + z", model_text)
        chunk_payload = res_chunks["structuredContent"]
        self.assertLess(len(json.dumps(chunk_payload).encode("utf-8")), 40_000)
        chunks = chunk_payload["uncached_chunks"]
        self.assertFalse(any("x = y + z" in c["text"] for c in chunks))
        abs_chunk = next(c for c in chunks if "supercritical one transition" in c["text"])

        # 3. Subagent publishes verified finding WITHOUT echoing hashes or file (mark_all_checked=True default)
        seq_before = studio.seq
        res_pub = dispatch(studio, "tools/call", {
            "name": "latex_publish_proofread",
            "arguments": {
                "tex_path": str(main),
                "issues": [
                    {
                        "category": "duplication",
                        "original": "supercritical one transition",
                        "replacement": "supercritical transition",
                        "message": "多余词「one」",
                    },
                    # Unbalanced brace issue must be rejected!
                    {
                        "chunk_id": abs_chunk["chunk_id"],
                        "category": "typo",
                        "original": "strong curvature",
                        "replacement": "strong {curvature",
                        "message": "bad brace",
                    },
                ],
            },
        })
        self.assertFalse(res_pub.get("isError"), res_pub)
        self.assertGreater(studio.seq, seq_before)
        self.assertIn("Published 1", res_pub["content"][0]["text"])
        self.assertIn("0 uncached remaining", res_pub["content"][0]["text"])
        pub_data = res_pub["structuredContent"]
        self.assertEqual(pub_data["published_count"], 1)
        self.assertEqual(pub_data["checked_count"], len(chunks))
        self.assertEqual(pub_data["uncached_count"], 0)
        self.assertEqual(pub_data["cached_chunks"], len(chunks))

        # 4. Subsequent app_proofread hits cache with 0 uncached chunks and exact span/line/sha256!
        res_cached = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_proofread",
            "arguments": {"tex_path": str(main)},
        })
        cached_st = res_cached["structuredContent"]
        self.assertEqual(cached_st["uncached_count"], 0)
        self.assertEqual(cached_st["cached_chunks"], len(chunks))
        dup_issue = next(it for it in cached_st["issues"] if it["original"] == "supercritical one transition")
        text_disk = main.read_bytes().decode("utf-8")
        s, e = dup_issue["span"]
        self.assertEqual(text_disk[s:e], "supercritical one transition")
        self.assertEqual(dup_issue["line"], 5)
        self.assertEqual(dup_issue["source_sha256"], hashlib.sha256(main.read_bytes()).hexdigest())
        # Verify the exact span returned by Proofreader applies cleanly via fix_diagnostics (including CRLF)
        res_apply = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_fix_diagnostics",
            "arguments": {
                "tex_path": str(main),
                "replacements": [{
                    "target_file": dup_issue["file"],
                    "source_sha256": dup_issue["source_sha256"],
                    "edit_span": dup_issue["span"],
                    "original_snippet": dup_issue["original"],
                    "replacement": dup_issue["replacement"],
                }],
            },
        })
        self.assertFalse(res_apply.get("isError"), res_apply)
        self.assertEqual(res_apply["structuredContent"]["applied_count"], 1)
        self.assertIn("supercritical transition", main.read_bytes().decode("utf-8"))
        self.assertNotIn("supercritical one transition", main.read_bytes().decode("utf-8"))

    def test_background_proofread_prepare_and_collect_transcript_and_truncated_full(self):
        from server.mcp_server import dispatch

        workspace = self.directory / "bg_proof_ws"
        workspace.mkdir()
        main = workspace / "main_v2.tex"
        content = (
            "\\documentclass{article}\r\n"
            "\\title{Helical Pipe Flow Study}\r\n"
            "\\begin{document}\r\n"
            "\\begin{abstract}\r\n"
            "A supercritical one transition emerges with a 20% increase in drag.\r\n"
            "\\end{abstract}\r\n"
            "We measure the velocity profile along the curved duct.\r\n"
            "\\end{document}\r\n"
        )
        main.write_bytes(content.encode("utf-8"))

        fake_agy = self.directory / "fake_agy"
        studio = Studio(self.directory / "bg_proof_data")
        self.addCleanup(studio.close)
        studio.proofreader._agy_dir = fake_agy
        studio.select(main, "normal")

        # 1. action="prepare" embeds numbered chunks + job_id in bg_prompt
        res_prep = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_proofread",
            "arguments": {"tex_path": str(main), "action": "prepare"},
        })
        self.assertFalse(res_prep.get("isError"), res_prep)
        prep = res_prep["structuredContent"]
        self.assertEqual(prep["status"], "prepared")
        self.assertTrue(prep["job_id"])
        self.assertGreater(prep["uncached_count"], 0)
        self.assertIn("supercritical one transition", prep["bg_prompt"])
        self.assertIn(prep["job_id"], prep["bg_prompt"])
        self.assertIn("latex_studio_proofread", prep["bg_prompt"])

        # 2. Reject invalid / path-traversal conversation_id
        bad_id = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_proofread",
            "arguments": {"tex_path": str(main), "action": "collect", "conversation_id": "../bad-uuid"},
        })
        self.assertTrue(bad_id.get("isError"))

        # 3. Missing transcript -> status="running", done=False
        conv_uuid = "11111111-2222-3333-4444-555555555555"
        res_wait = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_proofread",
            "arguments": {
                "tex_path": str(main), "action": "collect",
                "conversation_id": conv_uuid, "job_id": prep["job_id"],
            },
        })
        self.assertFalse(res_wait.get("isError"), res_wait)
        self.assertEqual(res_wait["structuredContent"]["status"], "running")
        self.assertFalse(res_wait["structuredContent"]["done"])

        # 4. Transcript with tool_calls (still delegating to subagent) -> still running!
        logs_dir = fake_agy / "brain" / conv_uuid / ".system_generated" / "logs"
        logs_dir.mkdir(parents=True)
        compact = logs_dir / "transcript.jsonl"
        step_delegating = {
            "step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
            "model": "gemini-4-neon",
            "content": '{"latex_studio_proofread": true, "issues": []}',
            "tool_calls": [{"name": "invoke_subagent", "args": {"Model": "flash_lite"}}],
        }
        compact.write_text(json.dumps(step_delegating) + "\n", encoding="utf-8")
        res_still = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_proofread",
            "arguments": {
                "tex_path": str(main), "action": "collect",
                "conversation_id": conv_uuid, "job_id": prep["job_id"],
            },
        })
        self.assertEqual(res_still["structuredContent"]["status"], "running")
        self.assertFalse(res_still["structuredContent"]["done"])

        # 5. Final PLANNER_RESPONSE (DONE, no tool_calls, fenced JSON incl. raw \% escape) -> parsed & cached!
        seq_before = studio.seq
        reply_content = (
            "- [c1] 'supercritical one transition' has stray leftover word 'one'; '20% increase' misses backslash.\n\n"
            "```json\n"
            f'{{"latex_studio_proofread": true, "job_id": "{prep["job_id"]}", "issues": ['
            '{"chunk_id": "c1", "category": "duplication", "original": "supercritical one transition", '
            '"replacement": "supercritical transition", "message": "多余数词 one"}, '
            '{"chunk_id": "c1", "category": "latex_punct", "original": "20% increase", '
            '"replacement": "20\\% increase", "message": "未转义百分号"}]}\n'
            "```\n"
        )
        step_final = {
            "step_index": 2, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
            "model": "gemini-3.5-flash-lite", "content": reply_content,
        }
        compact.write_text(
            json.dumps(step_delegating) + "\n" + json.dumps(step_final) + "\n",
            encoding="utf-8",
        )
        res_done = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_proofread",
            "arguments": {
                "tex_path": str(main), "action": "collect",
                "conversation_id": conv_uuid, "job_id": prep["job_id"],
            },
        })
        self.assertFalse(res_done.get("isError"), res_done)
        self.assertGreater(studio.seq, seq_before)
        done = res_done["structuredContent"]
        self.assertEqual(done["status"], "ok")
        self.assertTrue(done["done"])
        self.assertEqual(done["uncached_count"], 0)
        self.assertGreaterEqual(done["published_count"], 2)
        dup_it = next(i for i in done["issues"] if i["original"] == "supercritical one transition")
        pct_it = next(i for i in done["issues"] if i["original"] == "20% increase")
        self.assertEqual(pct_it["replacement"], r"20\% increase")
        s, e = dup_it["span"]
        self.assertEqual(main.read_bytes().decode("utf-8")[s:e], "supercritical one transition")
        self.assertEqual(dup_it["source_sha256"], hashlib.sha256(main.read_bytes()).hexdigest())

        # 6. Subsequent action="prepare" (force=False) returns already_cached without bg_prompt
        res_cached_prep = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_proofread",
            "arguments": {"tex_path": str(main), "action": "prepare"},
        })
        self.assertEqual(res_cached_prep["structuredContent"]["status"], "already_cached")
        self.assertNotIn("bg_prompt", res_cached_prep["structuredContent"])

        # 7. Truncated transcript.jsonl falls back cleanly to transcript_full.jsonl!
        res_force = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_proofread",
            "arguments": {"tex_path": str(main), "action": "prepare", "force": True},
        })
        force_job = res_force["structuredContent"]["job_id"]
        conv_uuid2 = "aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee"
        logs_dir2 = fake_agy / "brain" / conv_uuid2 / ".system_generated" / "logs"
        logs_dir2.mkdir(parents=True)
        full_reply = (
            "Analysis complete.\n"
            f'{{"latex_studio_proofread": true, "job_id": "{force_job}", "issues": ['
            '{"category": "duplication", "original": "supercritical one transition", '
            '"replacement": "supercritical transition", "message": "多余词 one"}]}'
        )
        trunc_row = {
            "step_index": 3, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
            "model": "flash_lite", "content": "Analysis complete.\n<truncated 500 bytes>",
            "truncated_fields": ["content"],
        }
        full_row = {
            "step_index": 3, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
            "model": "flash_lite", "content": full_reply,
        }
        (logs_dir2 / "transcript.jsonl").write_text(json.dumps(trunc_row) + "\n", encoding="utf-8")
        (logs_dir2 / "transcript_full.jsonl").write_text(json.dumps(full_row) + "\n", encoding="utf-8")

        res_trunc = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_proofread",
            "arguments": {
                "tex_path": str(main), "action": "collect",
                "conversation_id": conv_uuid2, "job_id": force_job,
            },
        })
        self.assertFalse(res_trunc.get("isError"), res_trunc)
        self.assertTrue(res_trunc["structuredContent"]["done"])
        self.assertEqual(res_trunc["structuredContent"]["published_count"], 1)
        self.assertEqual(res_trunc["structuredContent"]["uncached_count"], 0)

    def test_exporter_sanitizers_and_flatten(self):
        from server.exporter import (
            flatten_tex_inputs, strip_lineno_options, strip_note_macros, strip_tex_comments,
        )

        raw = (
            "\\documentclass[a4paper,lineno,11pt]{article}\n"
            "\\usepackage{lineno}\n"
            "\\newcommand{\\note}[1]{\\textcolor{red}{[#1]}}\n"
            "\\newcommand{\\foo}[1]{% keep macro brace continuation\n"
            "  \\textbf{#1}}\n"
            "\\begin{document}\n"
            "\\linenumbers\n"
            "% Full comment line to strip\n"
            "Drag increases by 20\\% here. \\note{Check $\\delta = 10^{-4}$ and \\emph{nested {braces}}!} Tail. % inline todo\n"
            "\\end{document}\n"
        )
        no_notes = strip_note_macros(raw)
        self.assertIn(r"\newcommand{\note}[1]", no_notes)
        self.assertNotIn("nested {braces}", no_notes)
        self.assertIn("Drag increases by 20\\% here. Tail.", no_notes)

        no_lineno = strip_lineno_options(no_notes)
        self.assertIn(r"\documentclass[a4paper,11pt]{article}", no_lineno)
        self.assertNotIn(r"\usepackage{lineno}", no_lineno)
        self.assertNotIn(r"\linenumbers", no_lineno)
        self.assertEqual(strip_lineno_options("\\documentclass[lineno]{jfm}\n"), "\\documentclass{jfm}\n")

        no_comments = strip_tex_comments(no_lineno)
        self.assertNotIn("Full comment line", no_comments)
        self.assertNotIn("inline todo", no_comments)
        self.assertIn(r"20\%", no_comments)
        self.assertIn(r"\newcommand{\foo}[1]{%", no_comments)

        # flatten_tex_inputs (including cycle protection)
        ws = self.directory / "flat_ws"
        ws.mkdir()
        (ws / "sec1.tex").write_text("Intro text.\\input{sec2}\n", encoding="utf-8")
        (ws / "sec2.tex").write_text("Deep text.\\input{sec1}\n", encoding="utf-8")
        main = ws / "main.tex"
        main.write_text("\\begin{document}\n\\input{sec1}\n\\end{document}\n", encoding="utf-8")
        flattened = flatten_tex_inputs(main, ws)
        self.assertIn("Intro text.", flattened)
        self.assertIn("Deep text.", flattened)
        self.assertNotIn(r"\input{sec1}", flattened)

    def test_exporter_arxiv_source_pdf_and_diff_pdf(self):
        import zipfile
        from server.exporter import normal_build_dir_for
        from server.mcp_server import dispatch

        ws = self.directory / "exp_proj"
        ws.mkdir()
        (ws / ".git").mkdir()
        (ws / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
        (ws / "figures").mkdir()
        (ws / "figures" / "fig_used.png").write_bytes(b"\x89PNG\r\n\x1a\nUSED")
        (ws / "figures" / "unused_draft.png").write_bytes(b"\x89PNG\r\n\x1a\nDRAFT")
        (ws / "custom.cls").write_text("\\LoadClass{article}\n", encoding="utf-8")
        (ws / "custom.bst").write_text("% bst\n", encoding="utf-8")
        (ws / "refs.bib").write_text("@article{k1, title={T}, author={A}, year={2025}}\n", encoding="utf-8")
        (ws / "sec_body.tex").write_text(
            "% subfile comment\nBody 15\\% text \\note{remove nested {note}} with \\includegraphics{figures/fig_used}.\n",
            encoding="utf-8",
        )
        (ws / "main.aux").write_text("aux noise\n", encoding="utf-8")
        (ws / "main.pdf").write_bytes(b"%PDF-compiled-main")
        main = ws / "main.tex"
        orig_main_text = (
            "\\documentclass[lineno]{article}\n"
            "\\newcommand{\\note}[1]{[#1]}\n"
            "\\begin{document}\n"
            "% main secret comment\n"
            "Hello \\note{author todo $x^{2}$}.\n"
            "\\input{sec_body}\n"
            "\\bibliographystyle{custom}\n"
            "\\bibliography{refs}\n"
            "\\end{document}\n"
        )
        main.write_text(orig_main_text, encoding="utf-8")

        studio = Studio(self.directory / "exp_data")
        self.addCleanup(studio.close)
        studio.projects.write_manifest(ws, main, project_name="MyPaper")
        studio.select(main, "normal")

        # Seed a compiled studio.bbl + studio.fls in normal build dir
        bdir = normal_build_dir_for(studio.compiler.root, main)
        bdir.mkdir(parents=True, exist_ok=True)
        (bdir / "studio.bbl").write_text("\\begin{thebibliography}{1}\\bibitem{k1}Ref\\end{thebibliography}\n", encoding="utf-8")
        (bdir / "studio.fls").write_text(
            f"INPUT {ws / 'custom.cls'}\nINPUT {ws / 'figures' / 'fig_used.png'}\n",
            encoding="utf-8",
        )

        # 1. arXiv ZIP export
        arxiv_out = self.directory / "out_arxiv.zip"
        res_arxiv = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_export",
            "arguments": {
                "action": "export",
                "tex_path": str(main),
                "mode": "arxiv_zip",
                "output_path": str(arxiv_out),
                "strip_notes": True,
                "strip_comments": True,
                "strip_lineno": True,
                "flatten_inputs": False,
            },
        })
        self.assertFalse(res_arxiv.get("isError"), res_arxiv)
        ax = res_arxiv["structuredContent"]
        self.assertTrue(ax["has_bbl"])
        self.assertEqual(ax["figure_count"], 1)
        self.assertEqual(ax["warnings"], [])
        self.assertIn("main.bbl", ax["included_files"])
        self.assertIn("figures/fig_used.png", ax["included_files"])
        self.assertIn("custom.cls", ax["included_files"])
        self.assertIn("custom.bst", ax["included_files"])
        self.assertNotIn("figures/unused_draft.png", ax["included_files"])
        self.assertNotIn("main.aux", ax["included_files"])
        self.assertNotIn("main.pdf", ax["included_files"])
        self.assertNotIn(".latex-studio.json", ax["included_files"])
        self.assertFalse(any(f.startswith(".git") for f in ax["included_files"]))
        with zipfile.ZipFile(arxiv_out, "r") as zf:
            z_main = zf.read("main.tex").decode("utf-8")
            z_sub = zf.read("sec_body.tex").decode("utf-8")
        self.assertNotIn("main secret comment", z_main)
        self.assertNotIn("author todo", z_main)
        self.assertIn(r"\documentclass{article}", z_main)
        self.assertNotIn("subfile comment", z_sub)
        self.assertNotIn("remove nested", z_sub)
        self.assertIn(r"15\%", z_sub)
        # Original source file on disk MUST be 100% untouched!
        self.assertEqual(main.read_text(encoding="utf-8"), orig_main_text)

        # 2. Flattened arXiv ZIP export
        flat_out = self.directory / "out_arxiv_flat.zip"
        res_flat = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_export",
            "arguments": {
                "action": "export", "tex_path": str(main), "mode": "arxiv_zip",
                "output_path": str(flat_out), "flatten_inputs": True, "strip_notes": True,
            },
        })
        self.assertFalse(res_flat.get("isError"), res_flat)
        with zipfile.ZipFile(flat_out, "r") as zf:
            self.assertNotIn("sec_body.tex", zf.namelist())
            self.assertIn("Body 15\\% text", zf.read("main.tex").decode("utf-8"))

        # 3. Overleaf / Source ZIP export
        src_out = self.directory / "out_source.zip"
        res_src = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_export",
            "arguments": {"action": "export", "tex_path": str(main), "mode": "source_zip", "output_path": str(src_out)},
        })
        self.assertFalse(res_src.get("isError"), res_src)
        sd = res_src["structuredContent"]
        self.assertIn("refs.bib", sd["included_files"])
        self.assertIn("main.tex", sd["included_files"])
        self.assertIn("sec_body.tex", sd["included_files"])
        self.assertIn("figures/fig_used.png", sd["included_files"])
        self.assertNotIn("main.pdf", sd["included_files"])
        self.assertNotIn("main.aux", sd["included_files"])
        self.assertNotIn(".latex-studio.json", sd["included_files"])

        # 4. diff_pdf errors cleanly when no diff snapshot exists, succeeds when present
        res_nodiff = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_export",
            "arguments": {"action": "export", "tex_path": str(main), "mode": "diff_pdf"},
        })
        self.assertTrue(res_nodiff.get("isError"))

        fake_norm = SimpleNamespace(pdf=b"%PDF-1.4 NORMAL")
        fake_diff = SimpleNamespace(pdf=b"%PDF-1.4 DIFF")
        pdf_out = self.directory / "out_clean.pdf"
        diff_out = self.directory / "out_diff.pdf"
        with patch.object(studio, "snapshot_for", side_effect=lambda p, m: fake_norm if m == "normal" else fake_diff):
            res_pdf = dispatch(studio, "tools/call", {
                "name": "latex_studio_app_export",
                "arguments": {"action": "export", "tex_path": str(main), "mode": "pdf", "output_path": str(pdf_out)},
            })
            res_diff = dispatch(studio, "tools/call", {
                "name": "latex_studio_app_export",
                "arguments": {"action": "export", "tex_path": str(main), "mode": "diff_pdf", "output_path": str(diff_out)},
            })
        self.assertFalse(res_pdf.get("isError"), res_pdf)
        self.assertFalse(res_diff.get("isError"), res_diff)
        self.assertEqual(pdf_out.read_bytes(), b"%PDF-1.4 NORMAL")
        self.assertEqual(diff_out.read_bytes(), b"%PDF-1.4 DIFF")

        # 5. Live sanitized PDF recompile (strip_notes=True, strip_lineno=True) on minimal valid TeX
        min_ws = self.directory / "exp_min_pdf"
        min_ws.mkdir()
        min_tex = min_ws / "doc.tex"
        min_tex.write_text(
            "\\documentclass{article}\n"
            "\\newcommand{\\note}[1]{[#1]}\n"
            "\\begin{document}\n"
            "Clean body text \\note{secret review note}.\n"
            "\\end{document}\n",
            encoding="utf-8",
        )
        studio.select(min_tex, "normal")
        san_pdf = self.directory / "out_sanitized.pdf"
        res_san = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_export",
            "arguments": {
                "action": "export", "tex_path": str(min_tex), "mode": "pdf",
                "output_path": str(san_pdf), "strip_notes": True, "strip_lineno": True,
            },
        })
        self.assertFalse(res_san.get("isError"), res_san)
        self.assertTrue(san_pdf.is_file())
        with fitz.open(san_pdf) as doc_pdf:
            extracted = "".join(page.get_text() for page in doc_pdf)
        self.assertIn("Clean body text", extracted)
        self.assertNotIn("secret review note", extracted)
        self.assertIn("secret review note", min_tex.read_text(encoding="utf-8"))

    @patch("server.mcp_server.is_turbo_available", return_value=False)
    def test_remarks_extract_instrument_crud_and_pdflatex_compile(self, _unavailable):
        from server.mcp_server import dispatch
        from server.remarks import (
            delete_remark_in_tex, extract_human_remarks, instrument_tex_with_remarks,
            update_remark_in_tex,
        )

        ws = self.directory / "rem_ws"
        ws.mkdir()
        tex = ws / "paper.tex"
        original_src = (
            "\\documentclass{article}\n"
            "% Preamble comment must be ignored\n"
            "\\begin{document}\n"
            "%%%%%%%%%%%%%%%%%%%%%%%%%%%%\n"
            "% ---- section divider ----\n"
            "% \\section{Commented Out Heading}\n"
            "% \\includegraphics{old_fig.png}\n"
            "Intro paragraph about pipe flow. % Double check the Reynolds number threshold across multiple lines of text so it wraps cleanly in the compiled PDF output\n"
            "% 请确认这里的中文备注不会导致 pdflatex 报错\n"
            "\\begin{equation}\n"
            "  E = mc^2 % Check energy equation normalization\n"
            "\\end{equation}\n"
            "\\begin{verbatim}\n"
            "% Not a remark inside verbatim\n"
            "\\end{verbatim}\n"
            "\\end{document}\n"
        )
        tex.write_text(original_src, encoding="utf-8")

        # 1. Extraction filters preamble, decorative rules, commented commands, and verbatim
        remarks = extract_human_remarks(original_src, str(tex))
        self.assertEqual(len(remarks), 3)
        self.assertEqual(remarks[0]["line"], 8)
        self.assertIn("Reynolds number threshold", remarks[0]["text"])
        self.assertFalse(remarks[0]["defer_after_env"])
        self.assertEqual(remarks[1]["line"], 9)
        self.assertIn("中文备注", remarks[1]["text"])
        self.assertEqual(remarks[2]["line"], 11)
        self.assertTrue(remarks[2]["defer_after_env"])

        # 2. Instrumentation preserves 1:1 line count and safely handles CJK + equation defer
        inst, meta = instrument_tex_with_remarks(original_src, file_path=str(tex), is_unicode_engine=False)
        self.assertEqual(len(inst.splitlines()), len(original_src.splitlines()))
        self.assertIn(r"\usepackage{xcolor}", inst)
        self.assertFalse(meta[0]["has_non_ascii_fallback"])
        self.assertTrue(meta[1]["has_non_ascii_fallback"])
        self.assertIn(r"\textbf{Note \#2}", inst)
        self.assertNotIn("中文备注", inst)
        # Equation remark deferred after \end{equation}
        self.assertIn(r"\end{equation}", inst)
        self.assertGreater(inst.index("Check energy equation"), inst.index(r"\end{equation}"))

        # 3. Live pdflatex compile via latex_studio_app_action(action="toggle_remarks", show_remarks=True)
        studio = Studio(self.directory / "rem_data")
        self.addCleanup(studio.close)
        studio.select(tex, "normal")
        studio.build(tex, wait=True, origin="app")

        res_on = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_action",
            "arguments": {"action": "toggle_remarks", "tex_path": str(tex), "show_remarks": True},
        })
        self.assertFalse(res_on.get("isError"), res_on)
        st_on = res_on["structuredContent"]
        self.assertTrue(st_on["show_remarks"])
        self.assertTrue(st_on["active_doc"]["show_remarks"])
        self.assertEqual(st_on["remarks_count"], 3)
        self.assertEqual(len(st_on["rendered_remarks"]), 3)
        # Multi-line wrapped remark #1 has valid [x0, y0, x1, y1] rects
        r1 = st_on["rendered_remarks"][0]
        self.assertEqual(r1["line"], 8)
        self.assertEqual(r1["page"], 1)
        self.assertGreaterEqual(len(r1["rects_bp"]), 1)
        self.assertEqual(len(r1["union_box_bp"]), 4)
        self.assertLess(r1["union_box_bp"][0], r1["union_box_bp"][2])
        self.assertLess(r1["union_box_bp"][1], r1["union_box_bp"][3])
        # CJK remark #2 keeps full UTF-8 text in metadata and compiled cleanly
        r2 = st_on["rendered_remarks"][1]
        self.assertTrue(r2["has_non_ascii_fallback"])
        self.assertIn("中文备注", r2["text"])
        # Original .tex on disk is 100% untouched!
        self.assertEqual(tex.read_text(encoding="utf-8"), original_src)

        # Toggle OFF switches back cleanly
        res_off = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_action",
            "arguments": {"action": "toggle_remarks", "tex_path": str(tex), "show_remarks": False},
        })
        self.assertFalse(res_off.get("isError"), res_off)
        self.assertFalse(res_off["structuredContent"]["show_remarks"])
        self.assertEqual(res_off["structuredContent"]["rendered_remarks"], [])
        self.assertEqual(res_off["structuredContent"]["remarks_count"], 3)

        # 4. CRUD: update inline & standalone remarks, then delete both
        update_remark_in_tex(tex, 8, "Updated inline remark")
        self.assertIn("Intro paragraph about pipe flow. % Updated inline remark", tex.read_text(encoding="utf-8"))
        update_remark_in_tex(tex, 9, "更新后的中文备注")
        self.assertIn("% 更新后的中文备注", tex.read_text(encoding="utf-8"))
        delete_remark_in_tex(tex, 9)
        self.assertNotIn("更新后的中文备注", tex.read_text(encoding="utf-8"))
        delete_remark_in_tex(tex, 8)
        after_del = tex.read_text(encoding="utf-8")
        self.assertIn("Intro paragraph about pipe flow.", after_del)
        self.assertNotIn("Updated inline remark", after_del)

    def test_right_click_resolve_anchor_and_insert_all_six_kinds(self):
        from server.mcp_server import dispatch

        ws = self.directory / "ctx_ws"
        ws.mkdir()
        (ws / ".git").mkdir()
        (ws / ".git" / "ignored.png").write_bytes(b"NO")
        (ws / "figures").mkdir()
        (ws / "figures" / "plot_a.png").write_bytes(b"\x89PNG\r\n\x1a\n")
        (ws / "draft-eps-converted-to.pdf").write_bytes(b"%PDF")
        (ws / "refs.bib").write_text(
            "@article{hof2008, author={Hof, B.}, title={Repeller}, year={2008}}\n",
            encoding="utf-8",
        )
        tex = ws / "manuscript.tex"
        tex.write_text(
            "\\documentclass{article}\n"
            "\\newcommand{\\Rey}{\\mathit{Re}}\n"
            "\\begin{document}\n"
            "Turbulent puffs decay stochastically in curved pipes.\n\n"
            "Next paragraph starts here.\n"
            "\\label{sec:intro}\n"
            "\\end{document}\n",
            encoding="utf-8",
        )

        studio = Studio(self.directory / "ctx_data")
        self.addCleanup(studio.close)
        studio.select(tex, "normal")
        studio.build(tex, wait=True, origin="app")

        # 1. resolve_insert_anchor returns source-free preview + figures + cites + macros
        res_anchor = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_action",
            "arguments": {
                "action": "resolve_insert_anchor",
                "tex_path": str(tex),
                "page": 1, "x_bp": 150.0, "y_bp": 135.0,
                "selected_text": "curved pipes",
            },
        })
        self.assertFalse(res_anchor.get("isError"), res_anchor)
        anc = res_anchor["structuredContent"]
        self.assertEqual(Path(anc["file"]).resolve(), tex.resolve())
        self.assertNotIn("manuscript.tex", anc["anchor_preview"])
        self.assertIn("curved pipes", anc["anchor_preview"])
        self.assertEqual(anc["available_figures"], ["figures/plot_a.png"])
        self.assertEqual(anc["available_cites"][0]["key"], "hof2008")
        self.assertIn(r"\Rey", anc["math_macros"])

        # 2. Insert all 6 kinds (mocking rebuild to stay fast, then asserting exact TeX output)
        with patch.object(studio, "build") as mocked_build, patch("server.mcp_server.is_turbo_available", return_value=False):
            # 2a. cite
            r_cite = dispatch(studio, "tools/call", {
                "name": "latex_studio_app_action",
                "arguments": {
                    "action": "insert_at_anchor", "tex_path": str(tex),
                    "file": str(tex), "line": 4, "inline_char_offset": anc["inline_char_offset"],
                    "insert_kind": "cite", "payload": {"command": "citep", "keys": ["hof2008"]},
                },
            })
            self.assertFalse(r_cite.get("isError"), r_cite)
            self.assertIn(r"\citep{hof2008}", tex.read_text(encoding="utf-8"))

            # 2b. ref
            r_ref = dispatch(studio, "tools/call", {
                "name": "latex_studio_app_action",
                "arguments": {
                    "action": "insert_at_anchor", "tex_path": str(tex),
                    "file": str(tex), "line": 4,
                    "insert_kind": "ref", "payload": {"key": "sec:intro", "prefix": "Section~"},
                },
            })
            self.assertFalse(r_ref.get("isError"), r_ref)
            self.assertIn(r"Section~\ref{sec:intro}", tex.read_text(encoding="utf-8"))

            # 2c. inline_math
            r_im = dispatch(studio, "tools/call", {
                "name": "latex_studio_app_action",
                "arguments": {
                    "action": "insert_at_anchor", "tex_path": str(tex),
                    "file": str(tex), "line": 4,
                    "insert_kind": "inline_math", "payload": {"latex": r"\delta = d/D"},
                },
            })
            self.assertFalse(r_im.get("isError"), r_im)
            self.assertIn(r"$\delta = d/D$", tex.read_text(encoding="utf-8"))

            # 2d. display_math
            r_dm = dispatch(studio, "tools/call", {
                "name": "latex_studio_app_action",
                "arguments": {
                    "action": "insert_at_anchor", "tex_path": str(tex),
                    "file": str(tex), "line": 4, "block_after_line": 4,
                    "insert_kind": "display_math", "payload": {"latex": "Re_c = 2040", "label": "eq:rec"},
                },
            })
            self.assertFalse(r_dm.get("isError"), r_dm)
            txt_dm = tex.read_text(encoding="utf-8")
            self.assertIn(r"\begin{equation}", txt_dm)
            self.assertIn(r"\label{eq:rec}", txt_dm)

            # 2e. figure (also auto-injects \usepackage{graphicx})
            r_fig = dispatch(studio, "tools/call", {
                "name": "latex_studio_app_action",
                "arguments": {
                    "action": "insert_at_anchor", "tex_path": str(tex),
                    "file": str(tex), "line": 4, "block_after_line": 4,
                    "insert_kind": "figure",
                    "payload": {
                        "path": "figures/plot_a.png", "width": r"0.8\textwidth",
                        "caption": "Lifetime curve.", "label": "fig:plot_a",
                    },
                },
            })
            self.assertFalse(r_fig.get("isError"), r_fig)
            txt_fig = tex.read_text(encoding="utf-8")
            self.assertIn(r"\usepackage{graphicx}", txt_fig)
            self.assertIn(r"\includegraphics[width=0.8\textwidth]{figures/plot_a.png}", txt_fig)
            self.assertIn(r"\caption{Lifetime curve.}", txt_fig)
            self.assertIn(r"\label{fig:plot_a}", txt_fig)

            # 2f. remark (auto-enables show_remarks=True!)
            r_rem = dispatch(studio, "tools/call", {
                "name": "latex_studio_app_action",
                "arguments": {
                    "action": "insert_at_anchor", "tex_path": str(tex),
                    "file": str(tex), "line": 4,
                    "insert_kind": "remark", "payload": {"text": "Add citation for weak curvature"},
                    "show_remarks": True,
                },
            })
            self.assertFalse(r_rem.get("isError"), r_rem)
            self.assertIn("% Add citation for weak curvature", tex.read_text(encoding="utf-8"))
            self.assertTrue(studio.documents[tex].show_remarks)
            self.assertEqual(mocked_build.call_count, 6)

    @patch("server.mcp_server.is_turbo_available", return_value=False)
    def test_figures_scan_update_and_action_roundtrip(self, _unavailable):
        from server.figures import scan_includegraphics, update_figure_in_tex
        from server.mcp_server import dispatch

        ws = self.directory / "fig_ws"
        ws.mkdir()
        (ws / "figures").mkdir()
        img1 = ws / "figures" / "fig_a.png"
        img2 = ws / "figures" / "fig_b.png"
        Image.new("RGB", (320, 160), (20, 120, 200)).save(img1)
        Image.new("RGB", (240, 180), (200, 80, 40)).save(img2)

        # 1. Parsing & update_figure_in_tex across all option variants
        opts_tex = ws / "opts.tex"
        opts_tex.write_text(
            "\\documentclass{article}\n"
            "\\usepackage{graphicx}\n"
            "\\begin{document}\n"
            "\\includegraphics[trim=1cm 2cm 3cm 4cm, clip, width=0.7\\textwidth, angle=90]{figures/fig_a.png}\n"
            "\\includegraphics[scale=0.5]{figures/fig_a.png}\n"
            "\\includegraphics{figures/fig_a.png}\n"
            "\\begin{minipage}{0.48\\textwidth}\n"
            "  \\includegraphics[width=0.9\\linewidth]{figures/fig_a.png}\n"
            "\\end{minipage}\n"
            "\\end{document}\n",
            encoding="utf-8",
        )
        scanned = scan_includegraphics(opts_tex, ws)
        self.assertEqual(len(scanned), 4)
        self.assertEqual((scanned[0]["width_value"], scanned[0]["width_unit"]), (0.7, r"\textwidth"))
        self.assertEqual((scanned[1]["width_value"], scanned[1]["width_unit"]), (0.5, "scale"))
        self.assertEqual((scanned[2]["width_value"], scanned[2]["width_unit"]), (None, r"\textwidth"))
        self.assertEqual((scanned[3]["width_value"], scanned[3]["width_unit"]), (0.9, r"\linewidth"))

        update_figure_in_tex(opts_tex, 4, new_width_ratio=0.75)
        self.assertIn(
            r"\includegraphics[trim=1cm 2cm 3cm 4cm, clip, width=0.75\textwidth, angle=90]{figures/fig_a.png}",
            opts_tex.read_text(encoding="utf-8"),
        )
        update_figure_in_tex(opts_tex, 5, new_width_ratio=1.2)  # clamped to 1.0 -> width=\textwidth
        self.assertIn(r"\includegraphics[width=\textwidth]{figures/fig_a.png}", opts_tex.read_text(encoding="utf-8"))
        update_figure_in_tex(opts_tex, 6, new_width_ratio=0.05, new_path="figures/fig_b.png")  # clamped to 0.15
        self.assertIn(r"\includegraphics[width=0.15\textwidth]{figures/fig_b.png}", opts_tex.read_text(encoding="utf-8"))
        update_figure_in_tex(opts_tex, 8, new_width_ratio=0.6)  # preserves \linewidth inside minipage
        self.assertIn(r"\includegraphics[width=0.6\linewidth]{figures/fig_a.png}", opts_tex.read_text(encoding="utf-8"))

        # 2. Live compile + rendered_figures bbox + list_figures + update_figure resize/replace roundtrip
        tex = ws / "paper.tex"
        tex.write_text(
            "\\documentclass{article}\n"
            "\\usepackage{graphicx}\n"
            "\\begin{document}\n"
            "This paragraph provides full-width body text across the column so textwidth estimation is accurate.\n\n"
            "\\begin{figure}[htbp]\n"
            "  \\centering\n"
            "  \\includegraphics[width=0.8\\textwidth]{figures/fig_a.png}\n"
            "  \\caption{Sample plot.}\n"
            "\\end{figure}\n"
            "\\end{document}\n",
            encoding="utf-8",
        )
        studio = Studio(self.directory / "fig_data")
        self.addCleanup(studio.close)
        studio.select(tex, "normal")
        studio.build(tex, wait=True, origin="app")

        st1 = studio.state(tex_path=tex, override_path=True)
        self.assertEqual(len(st1["rendered_figures"]), 1)
        self.assertEqual(st1["rendered_figures"], st1["active_doc"]["rendered_figures"])
        f1 = st1["rendered_figures"][0]
        self.assertEqual(f1["line"], 8)
        self.assertEqual(f1["page"], 1)
        self.assertEqual(f1["current_ratio"], 0.8)
        w1 = f1["box_bp"][2] - f1["box_bp"][0]
        self.assertGreater(w1, 150.0)

        _, source = studio.app_action(
            "resolve_paragraph_edit", tex_path=tex, source_window=True, page=1,
            x_bp=(f1["box_bp"][0] + f1["box_bp"][2]) / 2,
            y_bp=(f1["box_bp"][1] + f1["box_bp"][3]) / 2,
        )
        self.assertTrue(source["direct_editable"])
        self.assertTrue(source["tex_snippet"].startswith(r"\begin{figure}"))
        self.assertIn(r"\caption{Sample plot.}", source["tex_snippet"])
        self.assertEqual(tex.read_bytes().decode("utf-8")[slice(*source["edit_span"])], source["tex_snippet"])

        res_list = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_action",
            "arguments": {"action": "list_figures", "tex_path": str(tex)},
        })
        self.assertFalse(res_list.get("isError"), res_list)
        self.assertEqual(res_list["structuredContent"]["available_figures"], ["figures/fig_a.png", "figures/fig_b.png"])

        res_upd = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_action",
            "arguments": {
                "action": "update_figure", "tex_path": str(tex),
                "file": str(tex), "line": 8,
                "new_width_ratio": 0.5, "new_path": "figures/fig_b.png",
            },
        })
        self.assertFalse(res_upd.get("isError"), res_upd)
        st2 = res_upd["structuredContent"]
        self.assertEqual(len(st2["rendered_figures"]), 1)
        f2 = st2["rendered_figures"][0]
        self.assertEqual(f2["path"], "figures/fig_b.png")
        self.assertEqual(f2["current_ratio"], 0.5)
        w2 = f2["box_bp"][2] - f2["box_bp"][0]
        self.assertLess(w2, w1 * 0.72)

    def test_speedup_pack_pdf_path_worker_auto_fmt_and_interactive_wait_false(self):
        from server.mcp_server import dispatch
        from server.renderer import Worker

        # 1. Zero-copy pdf_path loading in render_worker.py (no base64 PDF over stdin, no Windows file lock)
        pdf_file = self.directory / "sample_path.pdf"
        with fitz.open() as doc:
            pg = doc.new_page(width=300, height=400)
            pg.insert_text((50, 100), "Zero copy render check")
            doc.save(pdf_file)
        renderer = Renderer(self.directory / "ren_zero")
        self.addCleanup(renderer.close)
        snap = renderer.snapshot(pdf_file, self.directory / "missing.synctex.gz", self.directory / "dummy.tex")
        sent_messages = []
        orig_dumps = json.dumps

        def spy_dumps(obj, *args, **kwargs):
            if isinstance(obj, dict) and "build_id" in obj:
                sent_messages.append(dict(obj))
            return orig_dumps(obj, *args, **kwargs)

        with patch("server.renderer.json.dumps", side_effect=spy_dumps):
            out = renderer.render(snap, 1, 900)
        self.assertTrue(out["data_uri"].startswith("data:image/webp;base64,"))
        self.assertEqual(len(sent_messages), 1)
        self.assertIn("pdf_path", sent_messages[0])
        self.assertNotIn("pdf", sent_messages[0])
        # Verify worker released file handle immediately (Windows delete succeeds without PermissionError)
        snap.path.unlink()
        self.assertFalse(snap.path.exists())

        # 2. Auto-precompiled preamble .fmt cache (without \endofdump) + cache reuse + invalidation + fallback
        ws = self.directory / "fmt_ws"
        ws.mkdir()
        tex = ws / "main.tex"
        tex.write_text(
            "\\documentclass{article}\n"
            "\\usepackage{amsmath}\n"
            "\\begin{document}\n"
            "First body version $x^2 + y^2 = 1$.\n"
            "\\end{document}\n",
            encoding="utf-8",
        )
        studio = Studio(self.directory / "fmt_data")
        self.addCleanup(studio.close)
        studio.select(tex, "normal")

        r1 = studio.build(tex, wait=True, use_fmt=True, origin="app")
        self.assertEqual(r1["status"], "ok")
        self.assertTrue(r1["used_fmt"])
        bdir = studio.compiler.root / "normal" / hashlib.sha256(os.path.normcase(str(tex.resolve())).encode()).hexdigest()[:24]
        fmt_file = bdir / "studio-preamble.fmt"
        self.assertTrue(fmt_file.is_file())
        fmt_mtime_1 = fmt_file.stat().st_mtime_ns

        # Body-only edit reuses cached .fmt without re-dumping
        tex.write_text(
            "\\documentclass{article}\n"
            "\\usepackage{amsmath}\n"
            "\\begin{document}\n"
            "Second body version $a^2 + b^2 = c^2$.\n"
            "\\end{document}\n",
            encoding="utf-8",
        )
        r2 = studio.build(tex, wait=True, use_fmt=True, origin="app")
        self.assertEqual(r2["status"], "ok")
        self.assertTrue(r2["used_fmt"])
        self.assertEqual(fmt_file.stat().st_mtime_ns, fmt_mtime_1)

        # Corrupting cached .fmt cleanly falls back to standard pdflatex with status="ok"
        fmt_file.write_bytes(b"corrupt-fmt-bytes")
        tex.write_text(
            "\\documentclass{article}\n"
            "\\usepackage{amsmath}\n"
            "\\begin{document}\n"
            "Third body version after corrupt fmt.\n"
            "\\end{document}\n",
            encoding="utf-8",
        )
        r3 = studio.build(tex, wait=True, use_fmt=True, origin="app")
        self.assertEqual(r3["status"], "ok")
        self.assertFalse(r3["used_fmt"])

        # 3. Interactive edits call build(..., wait=False) and StudioState exposes compiling/busy
        st = studio.state(tex_path=tex, override_path=True)
        self.assertIn("compiling", st)
        self.assertIn("busy", st)
        self.assertEqual(st["compiling"], st["build_in_progress"])
        with patch.object(studio, "build") as spy_build, patch("server.mcp_server.is_turbo_available", return_value=False):
            res_ins = dispatch(studio, "tools/call", {
                "name": "latex_studio_app_action",
                "arguments": {
                    "action": "insert_at_anchor", "tex_path": str(tex),
                    "file": str(tex), "line": 4,
                    "insert_kind": "inline_math", "payload": {"latex": "z=0"},
                },
            })
        self.assertFalse(res_ins.get("isError"), res_ins)
        self.assertFalse(spy_build.call_args.kwargs["wait"])
        self.assertTrue(spy_build.call_args.kwargs["use_fmt"])

    def test_unicode_edit_anchors_report_paragraph_phrase_and_outer_byte_spans(self):
        source = self.directory / "unicode.tex"
        text = (
            "% Préface 😀\r\n\\documentclass{article}\r\n\\begin{document}\r\n"
            "Café readers verified \\textbf{laminar flow} under carefully controlled conditions.\r\n"
            "\\end{document}\r\n"
        )
        source.write_bytes(text.encode())
        studio = Studio(self.directory / "unicode-build")
        self.addCleanup(studio.close)
        result = studio.build(source, wait=True, origin="app")
        self.assertEqual(result["status"], "ok", result)
        snapshot = studio.snapshot_for(source, "normal")
        with fitz.open(stream=snapshot.pdf, filetype="pdf") as pdf:
            rect = pdf[0].search_for("laminar flow")[0]
        x, y = (rect.x0 + rect.x1) / 2, (rect.y0 + rect.y1) / 2
        _, paragraph = studio.app_action("resolve_paragraph_edit", tex_path=source, page=1, x_bp=x, y_bp=y)
        _, phrase = studio.synctex(snapshot.build_id, "inverse", page=1, x_bp=x, y_bp=y,
                                   rect_bp=[rect.x0, rect.y0, rect.width, rect.height], selected_text="laminar flow")
        self.assertTrue(paragraph["direct_editable"], paragraph)
        raw = source.read_bytes()
        self.assertEqual(paragraph["source_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertGreater(paragraph["byte_span"][0], paragraph["edit_span"]["start"])
        self.assertEqual(raw[slice(*paragraph["byte_span"])].decode(), paragraph["tex_snippet"])
        self.assertEqual(raw[slice(*phrase["phrase_byte_span"])].decode(), phrase["phrase_tex"])
        self.assertEqual(raw[slice(*phrase["outer_byte_span"])].decode(), r"\textbf{laminar flow}")

    @patch("server.mcp_server.is_turbo_available", return_value=False)
    def test_resolve_paragraph_edit_boundaries_scoped_cmds_and_inplace_debounce(self, _unavailable):
        import time as _time
        from server.mcp_server import dispatch

        ws = self.directory / "para_edit_ws"
        ws.mkdir()
        (ws / "refs.bib").write_text(
            "@article{hof2008, author={Hof, B.}, title={Repeller}, year={2008}}\n",
            encoding="utf-8",
        )
        tex = ws / "paper.tex"
        tex.write_text(
            "\\documentclass{article}\n"
            "\\newcommand{\\Rey}{\\mathit{Re}}\n"
            "\\newcommand{\\De}{\\mathit{De}}\n"
            "\\newcommand{\\aff}[1]{$^{#1}$}\n"
            "\\title{Centered Article Title}\n"
            "\\author{Test Author\\aff{1}}\n"
            "\\date{}\n"
            "\\begin{document}\n"
            "\\maketitle\n"
            "\\section{Introduction Heading}\n"
            "First paragraph line one discusses turbulent puffs in a pipe with $\\De = \\Rey\\sqrt{\\delta} \\approx 12$.\n"
            "Second line of the same paragraph cites \\cite{hof2008} at $\\Rey = 2040$ across long curved pipes.\n"
            "% standalone remark boundary\n"
            "Third line starts a separate block after comment.\n\n"
            "\\begin{equation}\n"
            "  E = mc^2\n"
            "\\end{equation}\n"
            "\\begin{figure}[htbp]\n"
            "  \\caption{Caption text describing the experimental setup.}\n"
            "\\end{figure}\n"
            "\\end{document}\n",
            encoding="utf-8",
        )
        studio = Studio(self.directory / "para_edit_data")
        self.addCleanup(studio.close)
        studio.select(tex, "normal")
        studio.build(tex, wait=True, origin="app")
        snap = studio.snapshot_for(tex, "normal")

        # Locate rendered coordinates of title, author, "turbulent", "Introduction Heading", and "Caption text"
        with fitz.open(stream=snap.pdf, filetype="pdf") as doc:
            pg = doc[0]
            r_title = pg.search_for("Centered Article")[0]
            r_author = pg.search_for("Test Author")[0]
            r_para = pg.search_for("turbulent")[0]
            r_sec = pg.search_for("Introduction Heading")[0]
            r_cap = pg.search_for("experimental setup")[0]

        # 1. Prose paragraph resolution: expands across lines 10-11, stops at \section above and % comment below
        t0 = _time.perf_counter()
        res_p = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_action",
            "arguments": {
                "action": "resolve_paragraph_edit", "tex_path": str(tex),
                "page": 1,
                "x_bp": (r_para.x0 + r_para.x1) * 0.5,
                "y_bp": (r_para.y0 + r_para.y1) * 0.5,
                "clicked_word": "turbulent",
            },
        })
        elapsed_ms = (_time.perf_counter() - t0) * 1000
        self.assertFalse(res_p.get("isError"), res_p)
        pa = res_p["structuredContent"]
        self.assertTrue(pa["direct_editable"], pa)
        self.assertEqual(pa["line"], 11)
        self.assertIn("First paragraph line one discusses turbulent puffs", pa["tex_snippet"])
        self.assertIn("Second line of the same paragraph", pa["tex_snippet"])
        self.assertNotIn("Introduction Heading", pa["tex_snippet"])
        self.assertNotIn("standalone remark", pa["tex_snippet"])
        self.assertNotIn("separate block", pa["tex_snippet"])
        self.assertEqual(len(pa["paragraph_box_bp"]), 4)
        self.assertGreater(pa["paragraph_box_bp"][2], pa["paragraph_box_bp"][0] + 100)
        self.assertGreater(pa["font_size_bp"], 7.0)
        self.assertGreater(pa["line_height_bp"], pa["font_size_bp"])
        self.assertGreater(pa["first_baseline_y_bp"], pa["paragraph_box_bp"][1])
        self.assertGreaterEqual(pa["font_ascent_bp"], pa["font_size_bp"] * 0.55)
        self.assertGreaterEqual(pa["line_count"], 2)
        self.assertEqual(len(pa["pdf_lines"]), pa["line_count"])
        for pl in pa["pdf_lines"]:
            self.assertIn("text", pl)
            self.assertGreater(pl["width_bp"], 20.0, f"Unexpected phantom stub in pdf_lines: {pl}")
            self.assertNotEqual(pl["text"].strip(), "√", f"Phantom sqrt radical leaked into pdf_lines: {pa['pdf_lines']}")
            self.assertAlmostEqual(pl["x1_bp"] - pl["x0_bp"], pl["width_bp"], delta=0.05)
            self.assertGreater(pl["baseline_y_bp"], pl["y0_bp"])
            cxs = pl["char_xs_bp"]
            self.assertEqual(len(cxs), len(pl["text"]) + 1)
            self.assertTrue(all(cxs[i] <= cxs[i + 1] for i in range(len(cxs) - 1)))
        self.assertGreaterEqual(pa["clicked_line_index"], 0)
        self.assertLess(pa["clicked_line_index"], pa["line_count"])
        clicked_pl = pa["pdf_lines"][pa["clicked_line_index"]]
        self.assertGreaterEqual(pa["clicked_char_in_line"], 0)
        self.assertLess(pa["clicked_char_in_line"], len(clicked_pl["char_xs_bp"]))
        self.assertAlmostEqual(
            clicked_pl["char_xs_bp"][pa["clicked_char_in_line"]],
            (r_para.x0 + r_para.x1) * 0.5,
            delta=6.0,
        )
        self.assertGreater(pa["last_line_width_ratio"], 0.0)
        self.assertLessEqual(pa["last_line_width_ratio"], 1.0)
        self.assertGreater(pa["caret_text_offset"], 10)
        self.assertIn(r"\Rey", pa["math_macros"])
        self.assertEqual(pa["available_cites"][0]["key"], "hof2008")
        self.assertLess(elapsed_ms, 500.0)

        # 2. Scoped title, author, section, and caption.
        res_title = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_action",
            "arguments": {
                "action": "resolve_paragraph_edit", "tex_path": str(tex),
                "page": 1,
                "x_bp": (r_title.x0 + r_title.x1) * 0.5,
                "y_bp": (r_title.y0 + r_title.y1) * 0.5,
                "clicked_word": "Centered",
            },
        })
        title_pa = res_title["structuredContent"]
        self.assertTrue(title_pa["direct_editable"], title_pa)
        self.assertEqual(title_pa["tex_snippet"], "Centered Article Title")
        self.assertEqual(title_pa["block_kind"], "title")
        self.assertEqual(title_pa["text_align"], "center")
        self.assertEqual(title_pa["first_line_indent_bp"], 0.0)
        self.assertEqual(title_pa["line_count"], 1)

        # Author with \aff{1} template macro never leaks raw \author{...} onto paper
        res_auth = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_action",
            "arguments": {
                "action": "resolve_paragraph_edit", "tex_path": str(tex),
                "page": 1,
                "x_bp": (r_author.x0 + r_author.x1) * 0.5,
                "y_bp": (r_author.y0 + r_author.y1) * 0.5,
                "clicked_word": "Test",
            },
        })
        auth_pa = res_auth["structuredContent"]
        self.assertTrue(auth_pa["direct_editable"], auth_pa)
        self.assertEqual(auth_pa["tex_snippet"], r"Test Author\aff{1}")

        res_sec = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_action",
            "arguments": {
                "action": "resolve_paragraph_edit", "tex_path": str(tex),
                "page": 1,
                "x_bp": (r_sec.x0 + r_sec.x1) * 0.5,
                "y_bp": (r_sec.y0 + r_sec.y1) * 0.5,
                "clicked_word": "Introduction",
            },
        })
        sec_pa = res_sec["structuredContent"]
        self.assertTrue(sec_pa["direct_editable"])
        self.assertEqual(sec_pa["tex_snippet"], "Introduction Heading")
        self.assertEqual(sec_pa["block_kind"], "heading")
        self.assertFalse(sec_pa["is_page_slice"])
        self.assertEqual(sec_pa["prefix_text"].strip(), "1")
        self.assertTrue(sec_pa["prefix_text"].endswith(" "))
        self.assertEqual(sec_pa["prefix_weight"], "bold")
        self.assertEqual(sec_pa["prefix_style"], "normal")
        self.assertEqual(sec_pa["font_weight"], "bold")
        self.assertEqual(sec_pa["font_style"], "normal")
        self.assertIn(sec_pa["text_align"], ("left", "center"))
        self.assertEqual(sec_pa["first_line_indent_bp"], 0.0)
        self.assertEqual(sec_pa["line_count"], 1)

        res_cap = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_action",
            "arguments": {
                "action": "resolve_paragraph_edit", "tex_path": str(tex),
                "page": 1,
                "x_bp": (r_cap.x0 + r_cap.x1) * 0.5,
                "y_bp": (r_cap.y0 + r_cap.y1) * 0.5,
                "clicked_word": "experimental",
            },
        })
        cap_pa = res_cap["structuredContent"]
        self.assertTrue(cap_pa["direct_editable"])
        self.assertEqual(
            cap_pa["tex_snippet"],
            "Caption text describing the experimental setup.",
        )
        self.assertEqual(cap_pa["block_kind"], "caption")
        self.assertFalse(cap_pa["is_page_slice"])
        self.assertEqual(cap_pa["prefix_text"], "Figure 1: ")
        self.assertIn(cap_pa["text_align"], ("left", "center", "justify"))
        self.assertEqual(cap_pa["first_line_indent_bp"], 0.0)

        # 3. Sequential debounced direct_edit saves using returned source_sha256 + edit_span never hit stale SHA
        with patch.object(studio, "build") as spy_build:
            s0, e0 = pa["edit_span"]["start"], pa["edit_span"]["end"]
            repl1 = pa["tex_snippet"].replace("turbulent puffs", "localized turbulent puffs")
            r_d1 = dispatch(studio, "tools/call", {
                "name": "latex_studio_app_direct_edit",
                "arguments": {
                    "tex_path": str(tex), "target_file": pa["file"],
                    "source_sha256": pa["source_sha256"],
                    "edit_span": [s0, e0],
                    "original_snippet": pa["tex_snippet"],
                    "replacement": repl1,
                },
            })
            self.assertFalse(r_d1.get("isError"), r_d1)
            d1 = r_d1["structuredContent"]
            self.assertIn("source_sha256", d1)
            self.assertIn("edit_span", d1)
            self.assertIn("state", d1)
            self.assertIsInstance(d1["state"].get("text_layer"), list)
            self.assertGreater(len(d1["state"]["text_layer"]), 0)
            self.assertGreater(len(d1["state"]["text_layer"][0]), 0)
            # Second sequential save right on top of first save using returned sha256 + edit_span!
            repl2 = repl1.replace("localized turbulent puffs", "decaying turbulent puffs")
            r_d2 = dispatch(studio, "tools/call", {
                "name": "latex_studio_app_direct_edit",
                "arguments": {
                    "tex_path": str(tex), "target_file": pa["file"],
                    "source_sha256": d1["source_sha256"],
                    "edit_span": d1["edit_span"],
                    "original_snippet": repl1,
                    "replacement": repl2,
                },
            })
            self.assertFalse(r_d2.get("isError"), r_d2)
            d2 = r_d2["structuredContent"]
            self.assertIsInstance(d2["state"].get("text_layer"), list)
            self.assertGreater(len(d2["state"]["text_layer"]), 0)
            self.assertIn("decaying turbulent puffs", tex.read_text(encoding="utf-8"))
            self.assertEqual(spy_build.call_count, 2)

    def test_edit_scopes_with_real_synctex_for_caption_metadata_color_table_and_equation(self):
        source = self.directory / "scopes.tex"
        source.write_text("\n".join((
            r"\documentclass{article}", r"\usepackage{amsmath,xcolor,booktabs}",
            r"\newcommand\affiliation[1]{\par#1\par}", r"\begin{document}",
            r"\affiliation{Institute of Fluid Mechanics}", r"\section{Measured Flow}",
            r"\textcolor{red}{Laminar to turbulent flow}",
            r"\begin{figure}[h]", r"\caption[Short entry]{Measured pressure at the", "downstream station.}", r"\end{figure}",
            r"\begin{tabular}{ll}", r"\toprule", r"First value & Copper alloy \\",
            r"Repeat & Repeat \\", r"\bottomrule", r"\end{tabular}",
            r"\begin{align}", r"x &= 42 \\", r"y &= 81", r"\end{align}", r"\end{document}",
        )) + "\n", encoding="utf-8")
        studio = Studio(self.directory / "studio")
        self.addCleanup(studio.close)
        studio.select(source, "normal")
        self.assertEqual(studio.build(source, wait=True, origin="app")["status"], "ok")
        snap = studio.snapshot_for(source, "normal")
        tagged = [word[4] for word in snap.text_layer()[0] if len(word) == 6]
        self.assertIn("Copper", tagged)
        self.assertIn("42", tagged)
        self.assertNotIn("Laminar", tagged)
        raw = source.read_bytes()
        cases = (
            ("Fluid Mechanics", "Institute of Fluid Mechanics", "metadata"),
            ("Measured Flow", "Measured Flow", "heading"),
            ("turbulent", r"\textcolor{red}{Laminar to turbulent flow}", "prose"),
            ("downstream station", "Measured pressure at the\ndownstream station.", "caption"),
            ("Copper alloy", "Copper alloy", "cell"),
            ("Repeat", "Repeat", "cell"),
            ("81", "\\begin{align}\nx &= 42 \\\\\ny &= 81\n\\end{align}", "math"),
        )
        with fitz.open(stream=snap.pdf, filetype="pdf") as pdf:
            for phrase, expected, kind in cases:
                hits = pdf[0].search_for(phrase)
                self.assertTrue(hits, phrase)
                for index, hit in enumerate(hits):
                    with self.subTest(phrase=phrase, occurrence=index):
                        _, anchor = studio.app_action("resolve_paragraph_edit", tex_path=source, page=1,
                                                      x_bp=(hit.x0 + hit.x1) / 2, y_bp=(hit.y0 + hit.y1) / 2)
                        self.assertTrue(anchor["direct_editable"], anchor)
                        self.assertEqual(anchor["block_kind"], kind)
                        a, b = anchor["byte_span"]
                        self.assertEqual(raw[a:b].decode().replace("\r\n", "\n"), expected)
                        if phrase == "Repeat":
                            self.assertEqual(a, raw.index(b"Repeat & Repeat") + (9 if index else 0))

    @patch("server.mcp_server.is_turbo_available", return_value=False)
    def test_resolve_paragraph_edit_cross_page_slicing_and_direct_edit(self, _unavailable):
        from server.mcp_server import dispatch

        ws = self.directory / "cross_page_ws"
        ws.mkdir()
        tex = ws / "paper.tex"
        tex.write_text(
            "\\documentclass{article}\n"
            "\\usepackage[a4paper,margin=2.5cm]{geometry}\n"
            "\\newcommand{\\Rey}{\\mathit{Re}}\n"
            "\\begin{document}\n"
            "\\section{Introduction}\n"
            "\\vspace*{20.8cm}\n"
            "Alpha opening sentence establishes baseline transition behavior in straight pipes at $\\Rey = 2040$ across long domains. "
            "Beta second sentence examines localized turbulent puffs undergoing spontaneous splitting near critical Reynolds numbers. "
            "Gamma third sentence compares straight pipe lifetime statistics with weak helical curvature effects reported previously. "
            "Delta fourth sentence highlights viscous dissipation balance inside coherent vortical structures along the wall. "
            "Epsilon fifth sentence measures downstream advection speed and spatial intermittency across twenty pipe diameters. "
            "Zeta sixth sentence introduces secondary Dean circulation that modifies the near-wall shear distribution strongly. "
            "Eta seventh sentence records pressure drop fluctuations during repeated puff interactions in curved ducts. "
            "Theta eighth sentence concludes the opening overview with asymptotic scaling predictions for laminarization.\n\n"
            "Second indented paragraph on page two verifies accurate first-line indentation detection without cross-page slicing. "
            "Additional text ensures this paragraph wraps onto at least two rendered lines on page two.\n"
            "\\end{document}\n",
            encoding="utf-8",
        )
        studio = Studio(self.directory / "cross_page_data")
        self.addCleanup(studio.close)
        studio.select(tex, "normal")
        b1 = studio.build(tex, wait=True, origin="app")
        self.assertEqual(b1["status"], "ok")
        snap = studio.snapshot_for(tex, "normal")

        with fitz.open(stream=snap.pdf, filetype="pdf") as doc:
            self.assertGreaterEqual(len(doc), 2, "Expected paragraph to span across 2 pages")
            r_p1 = doc[0].search_for("Alpha")[0]
            r_p2_cont = doc[1].search_for("laminarization")[0]
            r_p2_ind = doc[1].search_for("Second")[0]

        def resolve_at(pg: int, rect: fitz.Rect, word: str) -> dict:
            res = dispatch(studio, "tools/call", {
                "name": "latex_studio_app_action",
                "arguments": {
                    "action": "resolve_paragraph_edit", "tex_path": str(tex),
                    "page": pg,
                    "x_bp": (rect.x0 + rect.x1) * 0.5,
                    "y_bp": (rect.y0 + rect.y1) * 0.5,
                    "clicked_word": word,
                },
            })
            self.assertFalse(res.get("isError"), res)
            return res["structuredContent"]

        pa1 = resolve_at(1, r_p1, "Alpha")
        pa2 = resolve_at(2, r_p2_cont, "Theta")
        pa2_ind = resolve_at(2, r_p2_ind, "Second")

        # Page 1 bottom half: clipped strictly to Page 1's rendered text, brace-balanced, excludes Page 2 tail
        self.assertTrue(pa1["direct_editable"], pa1)
        self.assertTrue(pa1["is_page_slice"], pa1)
        self.assertEqual(pa1["block_kind"], "prose")
        self.assertIn("Alpha opening", pa1["tex_snippet"])
        self.assertIn(r"$\Rey = 2040$", pa1["tex_snippet"])
        self.assertNotIn("Theta eighth", pa1["tex_snippet"])
        self.assertEqual(pa1["tex_snippet"].count("{"), pa1["tex_snippet"].count("}"))
        self.assertEqual(pa1["tex_snippet"].count("$") % 2, 0)

        # Page 2 top continuation half: clipped strictly to Page 2, indent forced to 0.0, non-overlapping with P1
        self.assertTrue(pa2["direct_editable"], pa2)
        self.assertTrue(pa2["is_page_slice"], pa2)
        self.assertEqual(pa2["first_line_indent_bp"], 0.0)
        self.assertEqual(pa2["block_kind"], "prose")
        self.assertIn("Theta eighth", pa2["tex_snippet"])
        self.assertNotIn("Alpha opening", pa2["tex_snippet"])
        self.assertGreaterEqual(pa2["edit_span"]["start"], pa1["edit_span"]["end"])
        self.assertEqual(pa2["tex_snippet"].count("{"), pa2["tex_snippet"].count("}"))
        self.assertEqual(pa2["tex_snippet"].count("$") % 2, 0)

        # Page 2 normal indented paragraph: not a page slice, positive indentation
        self.assertTrue(pa2_ind["direct_editable"], pa2_ind)
        self.assertFalse(pa2_ind["is_page_slice"], pa2_ind)
        self.assertGreater(pa2_ind["first_line_indent_bp"], 8.0)

        # Editing Page 1's slice leaves Page 2's continuation half completely intact and recompiles cleanly
        repl = pa1["tex_snippet"].replace("Alpha opening sentence", "Alpha revised opening sentence")
        with patch.object(studio, "build"):
            ed = dispatch(studio, "tools/call", {
                "name": "latex_studio_app_direct_edit",
                "arguments": {
                    "tex_path": str(tex),
                    "target_file": pa1["file"],
                    "source_sha256": pa1["source_sha256"],
                    "edit_span": [pa1["edit_span"]["start"], pa1["edit_span"]["end"]],
                    "original_snippet": pa1["tex_snippet"],
                    "replacement": repl,
                },
            })
        self.assertFalse(ed.get("isError"), ed)
        updated = tex.read_text(encoding="utf-8")
        self.assertIn("Alpha revised opening sentence", updated)
        self.assertIn("Theta eighth sentence concludes the opening overview", updated)
        b2 = studio.build(tex, wait=True, origin="app")
        self.assertEqual(b2["status"], "ok")
        self.assertEqual(b2.get("error_count", 0), 0)

    def test_synctex_lookup_disambiguates_duplicate_phrase_by_context(self):
        from server.mcp_server import dispatch
        from server.synctex_engine import narrow_phrase_span

        ws = self.directory / "dup_phrase_ws"
        ws.mkdir()
        tex = ws / "paper.tex"
        tex_src = (
            "\\documentclass{article}\n"
            "\\begin{document}\n"
            "\\begin{abstract}\n"
            "Curvature is known to delay the transition to turbulence in pipe flow and, if strong enough, "
            "to render the laminar flow linearly unstable. "
            "Here we measure puff decay and splitting lifetimes for six weak curvatures. "
            "Weak curvature thus tunes the time scales of the transition without altering its nature.\n"
            "\\end{abstract}\n"
            "\\end{document}\n"
        )
        tex.write_text(tex_src, encoding="utf-8")
        tex_disk = tex.read_bytes().decode("utf-8")
        studio = Studio(self.directory / "dup_phrase_data")
        self.addCleanup(studio.close)
        studio.select(tex, "normal")
        b = studio.build(tex, wait=True, origin="app")
        self.assertEqual(b["status"], "ok")
        snap = studio.snapshot_for(tex, "normal")

        with fitz.open(stream=snap.pdf, filetype="pdf") as doc:
            hits = doc[0].search_for("the transition")
            self.assertGreaterEqual(len(hits), 2)
            r_first, r_second = hits[0], hits[-1]

        first_idx = tex_disk.index("delay the transition to turbulence") + len("delay ")
        second_idx = tex_disk.index("scales of the transition without altering") + len("scales of ")

        res1 = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_synctex_lookup",
            "arguments": {
                "build_id": snap.build_id, "direction": "inverse", "tex_path": str(tex),
                "page": 1,
                "x_bp": (r_first.x0 + r_first.x1) * 0.5,
                "y_bp": (r_first.y0 + r_first.y1) * 0.5,
                "rect_bp": [r_first.x0, r_first.y0, r_first.width, r_first.height],
                "selected_text": "the transition",
                "context_before": "known to delay",
                "context_after": "to turbulence",
            },
        })
        self.assertFalse(res1.get("isError"), res1)
        sc1 = res1["structuredContent"]
        self.assertEqual(sc1["phrase_tex"], "the transition")
        self.assertEqual(sc1["phrase_span"], [first_idx, first_idx + len("the transition")])

        res2 = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_synctex_lookup",
            "arguments": {
                "build_id": snap.build_id, "direction": "inverse", "tex_path": str(tex),
                "page": 1,
                "x_bp": (r_second.x0 + r_second.x1) * 0.5,
                "y_bp": (r_second.y0 + r_second.y1) * 0.5,
                "rect_bp": [r_second.x0, r_second.y0, r_second.width, r_second.height],
                "selected_text": "the transition",
                "context_before": "time scales of",
                "context_after": "without altering",
            },
        })
        self.assertFalse(res2.get("isError"), res2)
        sc2 = res2["structuredContent"]
        self.assertEqual(sc2["phrase_tex"], "the transition")
        self.assertEqual(sc2["phrase_span"], [second_idx, second_idx + len("the transition")])

        # Same-sentence duplicate phrase with inline macro neighbors
        same_sent = "Curvature delays the transition to turbulence, whereas \\emph{weak} tuning shifts the transition without altering."
        s1, e1 = narrow_phrase_span(same_sent, "the transition", context_before="Curvature delays", context_after="to turbulence")
        s2, e2 = narrow_phrase_span(same_sent, "the transition", context_before="weak tuning shifts", context_after="without altering")
        self.assertEqual(same_sent[s1:e1], "the transition")
        self.assertEqual(same_sent[s2:e2], "the transition")
        self.assertLess(s1, s2)
        self.assertTrue(same_sent[e1:].startswith(" to turbulence"))
        self.assertTrue(same_sent[e2:].startswith(" without altering"))

    def test_fix_diagnostics_batch_descending_spans_preamble_and_agent_prompt(self):
        from server.mcp_server import dispatch

        workspace = self.directory / "fix_diag"
        workspace.mkdir()
        main = workspace / "main_v2.tex"
        original_content = (
            "\\documentclass[lineno]{article}\r\n"
            "\\usepackage{xcolor}\r\n"
            "\\usepackage{hyperref}\r\n"
            "\\hypersetup{colorlinks=true}\r\n"
            "\\begin{document}\r\n"
            "The supercritical one transition occurs in the the pipe.\r\n"
            "An overfull line sits here.\r\n"
            "\\end{document}\r\n"
        )
        main.write_bytes(original_content.encode("utf-8"))
        studio = Studio(self.directory / "fix_diag_data")
        self.addCleanup(studio.close)
        studio.select(main, "normal")

        sha = hashlib.sha256(main.read_bytes()).hexdigest()
        s1 = original_content.index("supercritical one transition")
        s2 = original_content.index("the the")

        # Overlapping spans must raise cleanly without modifying file
        bad_overlap = dispatch(studio, "tools/call", {
            "name": "latex_studio_app_fix_diagnostics",
            "arguments": {
                "tex_path": str(main),
                "replacements": [
                    {"target_file": str(main), "source_sha256": sha, "edit_span": [s1, s1 + 17],
                     "original_snippet": "supercritical one", "replacement": "supercritical"},
                    {"target_file": str(main), "source_sha256": sha, "edit_span": [s1 + 14, s1 + 28],
                     "original_snippet": "one transition", "replacement": "transition"},
                ],
            },
        })
        self.assertTrue(bad_overlap.get("isError"))

        # Valid batch: 2 body replacements (passed out of order to verify descending application)
        # + both auto_fix_ids and one diagnostic for each agent route
        with patch.object(studio, "build", return_value={"status": "ok", "page_count": 1, "pass_count": 1}) as build_mock:
            res = dispatch(studio, "tools/call", {
                "name": "latex_studio_app_fix_diagnostics",
                "arguments": {
                    "tex_path": str(main),
                    "auto_fix_ids": ["hyperref_hypertexnames", "xcolor_colormodel"],
                    "replacements": [
                        {"target_file": str(main), "source_sha256": sha, "edit_span": [s1, s1 + len("supercritical one transition")],
                         "original_snippet": "supercritical one transition", "replacement": "supercritical transition"},
                        {"target_file": str(main), "source_sha256": sha, "edit_span": [s2, s2 + len("the the")],
                         "original_snippet": "the the", "replacement": "the"},
                    ],
                    "agent_items": [
                        {"kind": "error", "file": str(main), "line": 6, "message": "Missing $ inserted"},
                        {"kind": "Overfull", "file": str(main), "line": 7, "message": "Overfull \\hbox (12pt too wide)"},
                    ],
                },
            })
        self.assertFalse(res.get("isError"), res)
        payload = res["structuredContent"]
        self.assertEqual(payload["applied_count"], 4)
        build_mock.assert_called_once_with(main.resolve(), wait=False, origin="app")
        self.assertIn("Overfull", payload["agent_prompt"])
        self.assertIn("An overfull line sits here.", payload["agent_prompt"])
        self.assertIn("latex_compile", payload["agent_prompt"])
        self.assertNotIn("Missing $ inserted", payload["agent_prompt"])
        prompt = payload["compile_fix_prompt"]
        self.assertIn('invoke_subagent(TypeName="latex-fixer", Role="LaTeX Diagnostic Fixer", Model="flash",', prompt)
        self.assertIn(f"{main}:6", prompt)
        self.assertIn("Missing $ inserted", prompt)
        self.assertNotIn("Overfull", prompt)
        self.assertNotIn("supercritical", prompt)

        updated = main.read_bytes().decode("utf-8")
        self.assertIn("\\RequirePackage{xcolor}\r\n", updated)
        self.assertIn("\\PassOptionsToPackage{hypertexnames=false}{hyperref}\r\n", updated)
        self.assertIn("\\hypersetup{hypertexnames=false, colorlinks=true}", updated)
        self.assertLess(updated.index(r"\RequirePackage{xcolor}"), updated.index(r"\documentclass"))
        self.assertIn("The supercritical transition occurs in the pipe.", updated)
        entries = studio.checkpoints.list_entries(main)["entries"]
        self.assertEqual(entries[0]["label"], "诊断自动修复 (4 项)")

    def test_structural_fingerprints_and_real_workers(self):
        first, second = self.directory / "first.pdf", self.directory / "second.pdf"
        make_pdf(first)
        make_pdf(second, "Updated second page")
        renderer = Renderer(self.directory)
        self.addCleanup(renderer.close)
        old = renderer.snapshot(first, self.sync, self.source)
        new = renderer.snapshot(second, self.sync, self.source)
        self.assertEqual(old.page_fps[0], new.page_fps[0])
        self.assertNotEqual(old.page_fps[1], new.page_fps[1])
        self.assertTrue(old.path.is_file())
        first.unlink()
        second.unlink()
        with ThreadPoolExecutor(max_workers=2) as pool:
            whole = pool.submit(renderer.render, old, 1, 1100)
            clip = pool.submit(renderer.render, new, 1, 240, [30, 70, 60, 60])
            whole, clip = whole.result(), clip.result()
        self.assertEqual((whole["width_px"], whole["height_px"]), (1200, 1600))
        self.assertEqual((clip["width_px"], clip["height_px"]), (240, 240))
        for raster in (whole, clip):
            self.assertLess(len(raster["data_uri"].encode()), 700_000)
        image = Image.open(BytesIO(base64.b64decode(clip["data_uri"].split(",", 1)[1])))
        red, green, blue = image.convert("RGB").getpixel((120, 120))
        self.assertGreater(red, 230)
        self.assertLess(max(green, blue), 25)
        self.assertTrue(renderer.render(new, 1, 1200)["cache_hit"])
        self.assertEqual(len({worker.process.pid for worker in renderer.workers if worker.process}), 2)

    def test_synctex_coordinates_fuzzy_snippets_and_annotation_projection(self):
        index = SyncIndex(self.source, self.sync)
        forward = index.forward(search_text="laminar flow threshold is approximately two thousand", line=2)
        self.assertEqual(forward["resolved_line_range"], [3, 3])
        self.assertEqual(forward["page"], 1)
        x, y, _, height = forward["rects_bp"][0]
        self.assertAlmostEqual(x, 60, places=3)
        self.assertAlmostEqual(y, 90, places=3)
        self.assertAlmostEqual(height, 12, places=3)
        inverse = index.inverse(1, 60, 95, [56, 89, 8, 15], "laminar flow threshold")
        self.assertEqual((inverse["line_start"], inverse["line_end"]), (3, 3))
        self.assertEqual(inverse["file_uri"].casefold(), self.source.as_uri().casefold())
        self.assertIn(r"\emph", inverse["tex_snippet"])
        bibliography = self.directory / "studio.bbl"
        bibliography.write_text("Generated bibliography", encoding="utf-8")
        index.by_page[1].append((1, str(bibliography), 1, [60, 93, 3, 4], "x"))
        inverse = index.inverse(1, 61, 95, selected_text="laminar flow threshold")
        self.assertEqual(Path(inverse["file"]), self.source)
        annotations = Annotations(self.directory)
        entries = annotations.apply("add", self.source, {"selected_text": "laminar flow threshold"})
        restored = Annotations(self.directory).apply("list", self.source)
        self.assertEqual(restored, entries)
        self.assertEqual(annotations.project(restored, SimpleNamespace(forward=index.forward, build_id="new"))[0]["page"], 1)
        self.assertIsNotNone(locate_text(["a long paragraph with a typo"], "a long paragraph with typo"))

    def test_annotations_keep_saved_text_and_box_geometry_on_the_current_build(self):
        annotations = Annotations(self.directory)
        rects = [[55, 90, 27, 12], [87, 91, 19, 12], [112, 90, 45, 12]]
        box = [45, 130, 150, 57]
        annotations.apply("add", self.source, {"page": 1, "build_id": "active", "rects_bp": rects,
                                                "selected_text": "Puffs are triggered"})
        annotations.apply("add", self.source, {"page": 1, "build_id": "active", "crop_box_bp": box})
        restored = Annotations(self.directory).apply("list", self.source)
        forward = Mock(return_value={"page": None, "rects_bp": []})
        active = SimpleNamespace(build_id="active", forward=forward)
        projected = annotations.project(restored, active)
        self.assertEqual(projected[0]["rects_bp"], rects)
        self.assertEqual(projected[1]["crop_box_bp"], box)
        forward.assert_not_called()

        rebuilt = SimpleNamespace(build_id="rebuilt", forward=forward)
        self.assertEqual(annotations.project(restored, rebuilt), restored)
        forward.return_value = {"page": 2, "rects_bp": [[65, 95, 20, 10], [66, 110, 30, 12]]}
        projected = annotations.project(restored, rebuilt)
        self.assertEqual((projected[1]["page"], projected[1]["build_id"]), (2, "rebuilt"))
        self.assertEqual(projected[1]["crop_box_bp"], [65, 95, 31, 27])

    def test_photo_like_webp_stays_under_wire_limit(self):
        size = (1200, 1200)
        noise = random.Random(4).randbytes(size[0] * size[1] * 3)
        image = Image.frombytes("RGB", size, noise)
        uri = b"data:image/webp;base64," + base64.b64encode(encode(image))
        self.assertLess(len(uri), 700_000)
        self.assertEqual(Image.open(BytesIO(base64.b64decode(uri.split(b",", 1)[1]))).format, "WEBP")

    def test_rotated_page_coordinates_are_shared_by_sync_and_crop(self):
        path = self.directory / "rotated.pdf"
        make_pdf(path, rotation=90)
        renderer = Renderer(self.directory)
        self.addCleanup(renderer.close)
        snapshot = renderer.snapshot(path, self.sync, self.source)
        self.assertEqual(snapshot.page_sizes[0], [400, 300])
        forward = snapshot.forward(line=3)
        x, y, w, h = forward["rects_bp"][0]
        self.assertAlmostEqual(x, 298, places=3)
        self.assertAlmostEqual(y, 60, places=3)
        self.assertEqual(snapshot.inverse(1, x + w / 2, y + h / 2)["line_start"], 3)
        raster = renderer.render(snapshot, 1, 100, [280, 40, 40, 40])
        image = Image.open(BytesIO(base64.b64decode(raster["data_uri"].split(",", 1)[1])))
        self.assertEqual(image.convert("RGB").getpixel((50, 50)), (255, 0, 0))

    def test_point_only_inverse_uses_pdf_words_to_disambiguate_sources(self):
        pdf = self.directory / "words.pdf"
        with fitz.open() as document:
            page = document.new_page(width=300, height=400)
            page.insert_text((50, 100), "laminar flow threshold")
            document.save(pdf)
        renderer = Renderer(self.directory)
        self.addCleanup(renderer.close)
        snapshot = renderer.snapshot(pdf, self.sync, self.source)
        bibliography = self.directory / "studio.bbl"
        bibliography.write_text("Generated bibliography", encoding="utf-8")
        snapshot.index.by_page[1].append((1, str(bibliography), 1, [52, 93, 3, 4], "x"))
        self.assertEqual(Path(snapshot.index.inverse(1, 53, 95)["file"]), bibliography)
        result = snapshot.inverse(1, 53, 95)
        self.assertEqual(Path(result["file"]), self.source)
        self.assertEqual(result["selected_text"], "")


class ProjectHubTests(TemporaryCase):
    def setUp(self):
        super().setUp()
        self.data = self.directory / "data"
        self.studio = self.new_session()

    def new_session(self):
        studio = Studio(self.data)
        self.addCleanup(studio.close)
        return studio

    def make_project_with_two_mains(self):
        project, first = self.studio.projects.create_project(self.directory, "Paper", target_journal="JFM")
        alternate = project / "main_v2.tex"
        shutil.copyfile(first, alternate)
        self.studio.projects.write_manifest(project, alternate)
        return project, first, alternate

    def test_create_project_and_register(self):
        with patch.object(self.studio, "build") as build:
            _, result = self.studio.app_project("create_project", parent_dir=str(self.directory),
                                                project_name="Paper", target_journal="JFM")
        project = self.directory / "Paper"
        main = project / "main.tex"
        self.assertEqual(result["status"], "opened")
        self.assertEqual(result["tex_path"], str(main))
        build.assert_called_once_with(main, origin="app", wait=False)
        self.assertTrue((project / "figures").is_dir())
        for name in ("main.tex", "refs.bib", ".gitignore", MANIFEST_NAME):
            self.assertTrue((project / name).is_file())
        self.assertEqual(read_manifest(project)["target_journal"], "JFM")
        self.assertEqual(self.studio.documents[main].target_journal, "JFM")
        self.assertEqual(json.loads((self.data / "projects.json").read_text(encoding="utf-8")), [str(project)])
        self.assertEqual(result["projects"], ProjectRegistry(self.data).list_projects())
        self.assertEqual(result["projects"][0]["main_rel"], "main.tex")
        with self.assertRaisesRegex(ValueError, "已存在"):
            self.studio.projects.create_project(project, use_existing_dir=True)

    @unittest.skipUnless(shutil.which("pdflatex") and shutil.which("bibtex"), "Requires pdflatex and BibTeX")
    def test_starter_templates_compile_with_resolved_citations(self):
        for template in ("article", "twocolumn", "report"):
            with self.subTest(template=template):
                _, main = self.studio.projects.create_project(
                    self.directory, template, template=template, paper_title="Geometry & Flow")
                result = self.studio.build(main, use_fmt=False, origin="app")
                self.assertEqual(result["status"], "ok", result)
                self.assertEqual(result["diagnostics"]["error_count"], 0, result)
                self.assertFalse(result["diagnostics"]["undefined_citations"], result)
                self.assertGreater(self.studio.public_doc(main, "normal")["page_count"], 0)

    def test_same_project_auto_mounts_in_independent_sessions(self):
        project, first, alternate = self.make_project_with_two_mains()
        for session in (self.studio, self.new_session()):
            with patch.object(session, "ensure") as ensure:
                _, opened = session.open(workspace_dir=str(project))
            self.assertTrue(opened["has_project_file"])
            self.assertEqual(set(opened["available_tex_files"]), {str(first), str(alternate)})
            self.assertEqual(opened["active_doc"]["tex_path"], str(alternate))
            self.assertEqual(opened["active_doc"]["target_journal"], "JFM")
            ensure.assert_called_once_with(alternate, True, None)
            state = session.state(workspace_dir=str(project), isolated=True)
            self.assertEqual(state["active_doc"]["tex_path"], str(alternate))

    def test_unrelated_workspace_never_mounts_active_project(self):
        project, _, alternate = self.make_project_with_two_mains()
        unrelated = self.directory / "ESP32"
        unrelated.mkdir()
        self.studio.select(alternate, "normal")
        self.studio.scan(project)
        _, opened = self.studio.open(workspace_dir=str(unrelated), compile_if_needed=False)
        for state in (opened, self.studio.state(workspace_dir=str(unrelated), isolated=True)):
            self.assertEqual(state["workspace_dir"], str(unrelated))
            self.assertIsNone(state["active_doc"])
            self.assertIsNone(state["focus_target"])
            self.assertIsNone(state["diagnostics"])
            self.assertFalse(state["has_project_file"])
            self.assertFalse(state["build_in_progress"])
            self.assertEqual(state["available_tex_files"], [])
            self.assertEqual(state["recent_tex_files"], [])
            self.assertEqual(state["projects"], [])
        unbound = self.studio.state(isolated=True)
        self.assertIsNone(unbound["workspace_dir"])
        self.assertIsNone(unbound["active_doc"])
        self.assertEqual(unbound["recent_tex_files"], [])
        self.assertEqual(unbound["projects"], [])
        self.assertEqual(self.studio.active, alternate)

    def test_app_switch_updates_main_for_next_session(self):
        project, first, alternate = self.make_project_with_two_mains()
        self.studio.select(alternate, "normal")
        before = read_manifest(project)
        with patch.object(self.studio, "build", return_value={"status": "ok", "tex_path": str(first), "page_count": 1, "pass_count": 1}):
            self.studio.app_compile(str(first), doc_mode="normal")
        after = read_manifest(project)
        self.assertEqual(after["main_tex"], "main.tex")
        for field in ("created_at", "project_name", "target_journal"):
            self.assertEqual(after[field], before[field])
        _, opened = self.new_session().open(workspace_dir=str(project), compile_if_needed=False)
        self.assertEqual(opened["active_doc"]["tex_path"], str(first))

    def test_open_requires_choice_and_journal_update_keeps_main(self):
        project, first, alternate = self.make_project_with_two_mains()
        (project / MANIFEST_NAME).unlink()
        _, choice = self.studio.app_project("open_project", project_dir=str(project))
        self.assertEqual(choice["status"], "choose_main")
        self.assertEqual(set(choice["candidates"]), {str(first), str(alternate)})
        self.assertFalse((project / MANIFEST_NAME).exists())
        with patch.object(self.studio, "build") as build:
            _, opened = self.studio.app_project("open_project", project_dir=str(project), main_tex=alternate.name)
        build.assert_called_once_with(alternate, origin="app", wait=False)
        self.assertEqual(opened["tex_path"], str(alternate))
        with patch.object(self.studio.superpowers, "prepare", return_value={"title": "Journal"}):
            self.studio.prepare_superpower("gatekeeper", str(first), target_journal="PRL")
        self.assertEqual(read_manifest(project)["main_tex"], alternate.name)
        self.assertEqual(read_manifest(project)["target_journal"], "PRL")

    def test_manifest_rejects_escapes_and_finds_nested_root(self):
        project, _, _ = self.make_project_with_two_mains()
        nested = project / "one" / "two" / "draft.tex"
        nested.parent.mkdir(parents=True)
        nested.touch()
        self.studio.projects.write_manifest(project, nested)
        self.assertEqual(read_manifest(project)["main_tex"], "one/two/draft.tex")
        self.assertEqual(find_project_root(nested), project)
        manifest = read_manifest(project)
        for value in ("../outside.tex", "C:outside.tex", "/outside.tex", "one\\draft.tex", "draft.pdf"):
            with self.subTest(path=value):
                with self.assertRaises(ValueError):
                    self.studio.projects.write_manifest(project, Path(value))
                (project / MANIFEST_NAME).write_text(json.dumps({**manifest, "main_tex": value}), encoding="utf-8")
                self.assertIsNone(read_manifest(project))
                self.assertEqual(self.studio.projects.list_projects(), [])

    def test_open_and_state_never_leak_session_or_other_projects(self):
        puff, _, puff_main = self.make_project_with_two_mains()
        snap_id = "0123456789abcdef0123456789abcdef"
        snap_dir = self.data / "snapshots" / snap_id
        snap_dir.mkdir(parents=True)
        make_pdf(snap_dir / "doc.pdf")
        (self.data / "session.json").write_text(json.dumps({
            "docs": {str(puff_main): {"snapshots": {"normal": snap_id}, "target_journal": "JFM"}}
        }), encoding="utf-8")

        fresh = self.new_session()
        fresh.workspace = ROOT
        _, opened = fresh.open(compile_if_needed=False)
        self.assertIsNone(opened["active_doc"])
        self.assertIsNone(opened["workspace_dir"])
        self.assertEqual(opened["available_tex_files"], [])
        self.assertEqual(opened["recent_tex_files"], [])
        self.assertEqual(opened["projects"], [])
        self.assertFalse(opened["has_project_file"])

        plugin_dir = self.directory / ".gemini" / "config" / "plugins" / "latex-studio"
        plugin_dir.mkdir(parents=True)
        (plugin_dir / "main.tex").write_text(r"\documentclass{article}", encoding="utf-8")
        self.assertTrue(_is_excluded_workspace(ROOT))
        self.assertTrue(_is_excluded_workspace(plugin_dir))
        fresh.workspace = plugin_dir
        _, opened_plugin = fresh.open(compile_if_needed=False)
        self.assertEqual(opened_plugin["available_tex_files"], [])
        self.assertEqual(opened_plugin["projects"], [])

        unrelated = self.directory / "OtherRepo"
        unrelated.mkdir()
        for isolated_state in (
            fresh.state(isolated=True),
            fresh.state(isolated=True, workspace_dir=str(unrelated)),
        ):
            self.assertIsNone(isolated_state["active_doc"])
            self.assertEqual(isolated_state["recent_tex_files"], [])
            self.assertEqual(isolated_state["projects"], [])

        with self.assertRaisesRegex(ValueError, "Build snapshot is unavailable"):
            fresh.resolve_snapshot("ffffffffffffffffffffffffffffffff")
        other_tex = unrelated / "other.tex"
        other_tex.write_text(r"\documentclass{article}", encoding="utf-8")
        fresh.select(puff_main, "normal")
        with self.assertRaisesRegex(ValueError, "Build snapshot is unavailable"):
            fresh.resolve_snapshot("missing", tex_path=str(other_tex))

    def test_open_project_binding_paths_and_build_error_resilience(self):
        unrelated, _, _ = self.make_project_with_two_mains()
        schema_props = TOOLS["latex_studio_app_project"][0]["inputSchema"]["properties"]
        self.assertIn("workspace_dir", schema_props)
        self.assertTrue(TOOLS["latex_studio_app_project"][0]["inputSchema"]["additionalProperties"] is False)

        # 1. Quoted Windows path binds cleanly and never leaks unrelated projects.
        paper_a = self.directory / "Paper Alpha"
        paper_a.mkdir()
        main_a = paper_a / "manuscript.tex"
        main_a.write_text(r"\documentclass{article}\begin{document}Hi\end{document}", encoding="utf-8")
        with patch.object(self.studio, "build") as build:
            _, res = self.studio.app_project("open_project", project_dir=f'  "{paper_a}"  ')
        build.assert_called_once_with(main_a, origin="app", wait=False)
        self.assertEqual(res["status"], "opened")
        self.assertEqual(res["workspace_dir"], str(paper_a))
        self.assertEqual(res["tex_path"], str(main_a))
        self.assertEqual(res["project"]["main_tex"], "manuscript.tex")
        self.assertEqual(res["project"]["project_dir"], str(paper_a))
        self.assertEqual(res["project"]["main_tex_abs"], str(main_a))
        self.assertEqual([p["project_dir"] for p in res["projects"]], [str(paper_a)])
        self.assertEqual(res["state"]["active_doc"]["tex_path"], str(main_a))
        self.assertIn("page_sizes_bp", res["state"]["active_doc"])
        self.assertIn("page_fps", res["state"]["active_doc"])
        self.assertIsInstance(res["state"]["outline"], list)
        self.assertIsInstance(res["state"]["annotations"], list)
        self.assertTrue(res["state"]["has_project_file"])
        self.assertNotIn(str(unrelated), json.dumps(res))

        # Auto-mount in a fresh Studio session.
        reopened_session = self.new_session()
        _, mounted = reopened_session.open(workspace_dir=str(paper_a), compile_if_needed=False)
        self.assertEqual(mounted["active_doc"]["tex_path"], str(main_a))
        self.assertEqual([p["project_dir"] for p in mounted["projects"]], [str(paper_a)])

        # 2. Relative project_dir resolved against workspace_dir.
        sub_proj = paper_a / "subproj"
        sub_proj.mkdir()
        sub_main = sub_proj / "sub.tex"
        sub_main.write_text(r"\documentclass{article}", encoding="utf-8")
        with patch.object(self.studio, "build"):
            _, rel_res = self.studio.app_project("open_project", project_dir="subproj", workspace_dir=str(paper_a))
        self.assertEqual(rel_res["workspace_dir"], str(sub_proj))
        self.assertEqual(rel_res["tex_path"], str(sub_main))

        # 3. Direct .tex file path binds existing manifest root, or workspace_dir, or parent.
        nested_dir = paper_a / "sections"
        nested_dir.mkdir()
        nested_tex = nested_dir / "intro.tex"
        nested_tex.write_text(r"\documentclass{article}", encoding="utf-8")
        with patch.object(self.studio, "build"):
            _, tex_res = self.studio.app_project("open_project", project_dir=str(nested_tex))
        self.assertEqual(tex_res["workspace_dir"], str(paper_a))
        self.assertEqual(tex_res["tex_path"], str(nested_tex))
        self.assertEqual(read_manifest(paper_a)["main_tex"], "sections/intro.tex")

        paper_b = self.directory / "Paper Beta"
        (paper_b / "chapters").mkdir(parents=True)
        chapter_tex = paper_b / "chapters" / "draft.tex"
        chapter_tex.write_text(r"\section{One}", encoding="utf-8")
        with patch.object(self.studio, "build"):
            _, ws_res = self.studio.app_project(
                "open_project", project_dir=str(chapter_tex), workspace_dir=str(paper_b)
            )
        self.assertEqual(ws_res["workspace_dir"], str(paper_b))
        self.assertEqual(ws_res["tex_path"], str(chapter_tex))
        self.assertEqual(read_manifest(paper_b)["main_tex"], "chapters/draft.tex")

        # 4. Binding still succeeds if self.build raises (e.g. pdflatex missing).
        paper_c = self.directory / "Paper Gamma"
        paper_c.mkdir()
        main_c = paper_c / "main.tex"
        main_c.write_text(r"\documentclass{article}", encoding="utf-8")
        with patch.object(self.studio, "build", side_effect=ValueError("pdflatex was not found")):
            _, err_res = self.studio.app_project("open_project", project_dir=str(paper_c))
        self.assertEqual(err_res["status"], "opened")
        self.assertEqual(err_res["project"]["main_tex"], "main.tex")
        self.assertIn("pdflatex was not found", err_res["compile_error"])
        self.assertEqual(err_res["state"]["active_doc"]["tex_path"], str(main_c))
        self.assertIsNotNone(read_manifest(paper_c))

        # 5. create_project accepts workspace_dir fallback when parent_dir is omitted.
        paper_d = self.directory / "Paper Delta"
        paper_d.mkdir()
        with patch.object(self.studio, "build"):
            _, created = self.studio.app_project(
                "create_project", workspace_dir=str(paper_d), use_existing_dir=True, paper_title="Delta"
            )
        self.assertEqual(created["status"], "opened")
        self.assertEqual(created["workspace_dir"], str(paper_d))
        self.assertEqual(created["project"]["project_dir"], str(paper_d))
        self.assertEqual(created["project"]["main_tex_abs"], str(paper_d / "main.tex"))
        self.assertIn("page_sizes_bp", created["state"]["active_doc"])
        self.assertIsInstance(created["state"]["outline"], list)
        self.assertTrue((paper_d / "main.tex").is_file())

        # 6. Successful build in open_project returns full non-compact state (page_sizes_bp, outline, annotations).
        paper_e = self.directory / "Paper Epsilon"
        paper_e.mkdir()
        main_e = paper_e / "main.tex"
        main_e.write_text(r"\documentclass{article}\begin{document}Built\end{document}", encoding="utf-8")
        built_pdf = self.directory / "built.pdf"
        built_sync = self.directory / "built.synctex.gz"
        make_pdf(built_pdf)
        make_sync(built_sync)

        def fake_compile(path, request, publish, **options):
            return publish(
                {"status": "ok", "pass_count": 1, "diagnostics": {"error_count": 0, "warnings_count": 0,
                                                                  "errors": [], "first_error": None,
                                                                  "overfull_boxes": [], "undefined_citations": [],
                                                                  "undefined_refs": []}},
                built_pdf, built_sync, path, {}, hashlib.sha256(path.read_bytes()).hexdigest(),
            )

        with patch.object(self.studio.compiler, "compile", side_effect=fake_compile):
            _, built_res = self.studio.app_project("open_project", project_dir=str(paper_e))
        self.assertEqual(built_res["status"], "opened")
        self.assertIsNotNone(built_res["state"]["active_doc"]["build_id"])
        self.assertEqual(built_res["state"]["active_doc"]["page_sizes_bp"], [[300.0, 400.0], [300.0, 400.0]])
        self.assertEqual(len(built_res["state"]["active_doc"]["page_fps"]), 2)
        self.assertIsInstance(built_res["state"]["outline"], list)
        self.assertIsInstance(built_res["state"]["annotations"], list)
        self.assertEqual(built_res["project"]["project_dir"], str(paper_e))
        self.assertEqual(built_res["project"]["main_tex_abs"], str(main_e))

        # 7. ~/... paths in project_dir and main_tex expand against home directory.
        fake_home = self.directory / "FakeHome"
        paper_home = fake_home / "HomePaper"
        (paper_home / "chapters").mkdir(parents=True)
        main_home = paper_home / "chapters" / "home_main.tex"
        main_home.write_text(r"\documentclass{article}", encoding="utf-8")
        with patch.dict(os.environ, {"USERPROFILE": str(fake_home), "HOME": str(fake_home)}), \
             patch.object(self.studio, "build"):
            _, home_res = self.studio.app_project(
                "open_project", project_dir="~/HomePaper", main_tex="~/HomePaper/chapters/home_main.tex"
            )
        self.assertEqual(home_res["workspace_dir"], str(paper_home))
        self.assertEqual(home_res["tex_path"], str(main_home))
        self.assertEqual(home_res["project"]["main_tex"], "chapters/home_main.tex")
        self.assertEqual(home_res["project"]["project_dir"], str(paper_home))
        self.assertEqual(home_res["project"]["main_tex_abs"], str(main_home))
        self.assertEqual(read_manifest(paper_home)["main_tex"], "chapters/home_main.tex")

    def test_pick_folder_handles_cancel_and_subprocess_error(self):
        expected_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        with patch("server.projects.subprocess.run",
                   return_value=SimpleNamespace(stdout=b"")) as run_mock:
            cancelled = self.studio.projects.pick_folder(str(self.directory))
        self.assertEqual(cancelled, {"path": "", "cancelled": True})
        self.assertEqual(run_mock.call_args.kwargs.get("creationflags"), expected_flags)

        chosen_dir = self.directory / "Picked"
        chosen_dir.mkdir()
        with patch("server.projects.subprocess.run",
                   return_value=SimpleNamespace(stdout=str(chosen_dir).encode("utf-8") + b"\n")):
            picked = self.studio.projects.pick_folder(str(chosen_dir))
        self.assertEqual(picked, {"path": os.path.normpath(str(chosen_dir))})

        with patch("server.projects.subprocess.run",
                   side_effect=subprocess.CalledProcessError(1, ["python"], stderr=b"tkinter unavailable")):
            failed = self.studio.projects.pick_folder(str(self.directory))
        self.assertEqual(failed, {"path": "", "error": "tkinter unavailable"})

        with patch("server.projects.subprocess.run",
                   side_effect=subprocess.TimeoutExpired(["python"], 120)):
            timed_out = self.studio.projects.pick_folder(str(self.directory))
        self.assertEqual(timed_out["path"], "")
        self.assertIn("timed out", timed_out["error"])

    def test_agy_projects_discovery_sorting_dedup_and_isolation(self):
        from contextlib import closing
        import sqlite3

        ws_root = self.directory / "Workspaces"
        local_root = self.directory / "LocalProjects"
        agy_dir = self.directory / "agy_data"
        appdata_dir = self.directory / "appdata_roaming"
        for folder in (ws_root, local_root, agy_dir, appdata_dir / "User" / "globalStorage"):
            folder.mkdir(parents=True)

        # (1) source == "agy" and has_manifest (Puff: 2 .tex files, main_v2.tex, JFM)
        puff_dir = ws_root / "Puff Paper"
        puff_dir.mkdir()
        (puff_dir / "main.tex").write_text(r"\documentclass{article}", encoding="utf-8")
        puff_main = puff_dir / "main_v2.tex"
        puff_main.write_text(r"\documentclass{jfm}", encoding="utf-8")
        self.studio.projects.write_manifest(puff_dir, puff_main, project_name="Puff", target_journal="JFM")
        # Also mirror symlink/same folder case-insensitively to verify "agy" beats "studio" and "local".

        # (2) source == "studio" and has_manifest (registered in Studio only, not in Agy DB)
        studio_only = self.directory / "StudioOnly"
        studio_only.mkdir()
        studio_main = studio_only / "article.tex"
        studio_main.write_text(r"\documentclass{article}", encoding="utf-8")
        self.studio.projects.write_manifest(studio_only, studio_main, project_name="StudioOnly", target_journal="PRF")

        # (3) source == "agy" and tex_count > 0 (no manifest; 1-level subdirs paper/ and docs/; deep/build ignored)
        agy_tex = ws_root / "AgyTexRepo"
        (agy_tex / "paper").mkdir(parents=True)
        (agy_tex / "docs").mkdir(parents=True)
        (agy_tex / "deep" / "nested").mkdir(parents=True)
        (agy_tex / "build").mkdir(parents=True)
        (agy_tex / "node_modules" / "pkg").mkdir(parents=True)
        (agy_tex / "paper" / "manuscript.tex").write_text(r"\documentclass{article}", encoding="utf-8")
        (agy_tex / "docs" / "supp.tex").write_text(r"\section{Supp}", encoding="utf-8")
        (agy_tex / "deep" / "nested" / "ignored_deep.tex").write_text(r"\section{Deep}", encoding="utf-8")
        (agy_tex / "build" / "ignored_build.tex").write_text(r"\section{Build}", encoding="utf-8")
        (agy_tex / "node_modules" / "pkg" / "ignored_nm.tex").write_text(r"\section{NM}", encoding="utf-8")

        # (4) source == "local" and tex_count > 0 (only in local_roots)
        local_tex = local_root / "LocalFluidPaper"
        (local_tex / "manuscript").mkdir(parents=True)
        (local_tex / "manuscript" / "draft.tex").write_text(r"\documentclass{article}", encoding="utf-8")
        # Empty local folder (neither Agy nor tex/manifest) must NOT clutter agy_projects
        (local_root / "EmptyLocalNonAgy").mkdir()

        # (5) Remaining "agy" projects (no manifest, tex_count == 0): ordered by recency then alphabetical
        agy_recent = ws_root / "ESP32"
        agy_recent.mkdir()
        agy_older = ws_root / "EDU"
        agy_older.mkdir()
        # Nested CLI-only sub-run folder inside EDU with 0 .tex should collapse into EDU
        cli_subrun = agy_older / "local" / "T-01" / "agy_run"
        cli_subrun.mkdir(parents=True)

        storage_b = ws_root / "ZetaApp"
        storage_b.mkdir()
        storage_a = ws_root / "AlphaApp"
        storage_a.mkdir()

        # Excluded folders that must never appear
        excluded_gemini = self.directory / ".gemini" / "antigravity" / "builtin"
        excluded_appdata = self.directory / "AppData" / "Local" / "Temp" / "btk_123"
        excluded_scratch = ws_root / "scratchpad" / "probe"
        excluded_worktree = ws_root / "worktrees" / "worker-1"
        for ex in (excluded_gemini, excluded_appdata, excluded_scratch, excluded_worktree):
            ex.mkdir(parents=True)
            (ex / "leak.tex").write_text(r"\documentclass{article}", encoding="utf-8")

        def encoded_win_uri(folder: Path, *, lower_drive=True, upper_leaf=False) -> str:
            posix = folder.resolve().as_posix()
            if os.name == "nt" and len(posix) >= 2 and posix[1] == ":":
                drive = posix[0].lower() if lower_drive else posix[0].upper()
                rest = posix[2:]
                if upper_leaf:
                    parent_part, _, leaf_part = rest.rpartition("/")
                    rest = f"{parent_part}/{leaf_part.upper()}"
                encoded_rest = "/".join(
                    part.replace(" ", "%20") for part in rest.split("/")
                )
                return f"file:///{drive}%3A{encoded_rest}"
            return folder.resolve().as_uri()

        puff_uri_encoded = encoded_win_uri(puff_dir, lower_drive=True)
        self.assertEqual(_uri_or_path_to_dir(puff_uri_encoded), puff_dir.resolve())
        if os.name == "nt":
            self.assertIn("%3A", puff_uri_encoded)
            two_slash = puff_uri_encoded.replace("file:///", "file://", 1)
            self.assertEqual(_uri_or_path_to_dir(two_slash), puff_dir.resolve())

        db_path = agy_dir / "conversation_summaries.db"
        with closing(sqlite3.connect(db_path)) as conn:
            with conn:
                conn.execute(
                    "CREATE TABLE conversation_summaries ("
                    "conversation_id TEXT PRIMARY KEY, workspace_uris TEXT NOT NULL, "
                    "last_modified_time TEXT NOT NULL, source TEXT NOT NULL DEFAULT '')"
                )
                conn.executemany(
                    "INSERT INTO conversation_summaries VALUES (?, ?, ?, ?)",
                    [
                        ("c1", json.dumps([puff_uri_encoded]), "2026-12-02 05:25:20.7263313+00:00", ""),
                        # Case-variant duplicate of Puff with older timestamp
                        ("c2", json.dumps([encoded_win_uri(puff_dir, lower_drive=False, upper_leaf=True)]),
                         "2026-11-01 01:00:00+00:00", ""),
                        ("c3", json.dumps([encoded_win_uri(agy_tex)]), "2026-12-01 10:00:00+00:00", ""),
                        ("c4", json.dumps([encoded_win_uri(agy_older)]), "2026-12-02 03:51:00+00:00", ""),
                        ("c5", json.dumps([encoded_win_uri(agy_recent)]), "2026-12-02 05:25:10+00:00", ""),
                        ("c6", json.dumps([encoded_win_uri(cli_subrun)]), "2026-12-02 06:00:00+00:00",
                         "CORTEX_TRAJECTORY_SOURCE_CLI"),
                        ("c7", json.dumps([
                            encoded_win_uri(excluded_gemini),
                            encoded_win_uri(excluded_appdata),
                            encoded_win_uri(excluded_scratch),
                            encoded_win_uri(excluded_worktree),
                            ROOT.as_uri(),
                            "https://example.com/not-local",
                            "file:///Z%3A/definitely_missing_drive_folder_xyz",
                        ]), "2026-12-02 07:00:00+00:00", ""),
                        ("c8", "not-valid-json", "2026-12-02 07:01:00+00:00", ""),
                    ],
                )

        storage_json = appdata_dir / "User" / "globalStorage" / "storage.json"
        storage_json.write_text(json.dumps({
            "profileAssociations": {
                "workspaces": {
                    encoded_win_uri(storage_b): "__default__profile__",
                    encoded_win_uri(excluded_gemini): "__default__profile__",
                }
            },
            "windowsState": {
                "lastActiveWindow": {"folder": encoded_win_uri(storage_a)},
                "openedWindows": [],
            },
        }), encoding="utf-8")

        items = self.studio.projects.list_agy_projects(
            agy_dir=agy_dir, appdata_dir=appdata_dir, local_roots=[local_root, ws_root]
        )
        expected_fields = {
            "project_dir", "project_name", "source", "has_manifest",
            "main_tex", "main_rel", "target_journal", "tex_count",
        }
        for item in items:
            self.assertEqual(set(item.keys()), expected_fields)

        self.assertEqual(
            [(item["project_name"], item["source"], item["has_manifest"], item["tex_count"]) for item in items],
            [
                ("Puff", "agy", True, 2),               # (1) agy + manifest (deduplicated; "agy" beats "studio"/"local")
                ("StudioOnly", "studio", True, 1),      # (2) manifest (non-agy)
                ("AgyTexRepo", "agy", False, 2),        # (3) agy + tex_count > 0 (shallow 1-level only)
                ("LocalFluidPaper", "local", False, 1), # (4) local + tex_count > 0
                ("ESP32", "agy", False, 0),             # (5) remaining agy: newer timestamp first
                ("EDU", "agy", False, 0),               # (5) remaining agy: older timestamp second
                ("AlphaApp", "agy", False, 0),          # (5) remaining agy: no timestamp -> alphabetical
                ("ZetaApp", "agy", False, 0),           # (5) remaining agy: no timestamp -> alphabetical
            ],
        )
        self.assertEqual(items[0]["project_dir"], os.path.normpath(str(puff_dir.resolve())))
        self.assertEqual(items[0]["main_tex"], os.path.normpath(str(puff_main.resolve())))
        self.assertEqual(items[0]["main_rel"], "main_v2.tex")
        self.assertEqual(items[0]["target_journal"], "JFM")
        self.assertEqual(items[2]["main_tex"], "")
        self.assertEqual(items[2]["main_rel"], "")
        self.assertEqual(items[2]["target_journal"], "")

        # Cap parameter works cleanly.
        self.assertEqual(
            len(self.studio.projects.list_agy_projects(
                agy_dir=agy_dir, appdata_dir=appdata_dir, local_roots=[local_root], limit=3
            )),
            3,
        )

        # Corrupt SQLite DB falls back gracefully to agyhub_summaries_proto.pb without raising.
        corrupt_agy = self.directory / "corrupt_agy"
        corrupt_agy.mkdir()
        (corrupt_agy / "conversation_summaries.db").write_bytes(b"corrupt sqlite header bytes")
        (corrupt_agy / "agyhub_summaries_proto.pb").write_bytes(
            b"\x0a\x20" + encoded_win_uri(agy_tex).encode("utf-8") + b"\x12\x00"
        )
        corrupt_appdata = self.directory / "corrupt_appdata"
        (corrupt_appdata / "User" / "globalStorage").mkdir(parents=True)
        (corrupt_appdata / "User" / "globalStorage" / "storage.json").write_text("{broken", encoding="utf-8")
        pb_items = self.studio.projects.list_agy_projects(
            agy_dir=corrupt_agy, appdata_dir=corrupt_appdata, local_roots=[]
        )
        self.assertIn(("AgyTexRepo", "agy"), [(x["project_name"], x["source"]) for x in pb_items])

        # Studio.app_project("list") exposes agy_projects while strictly preserving unbound session isolation!
        fresh = self.new_session()
        fresh.workspace = ROOT
        with patch.dict(os.environ, {"ANTIGRAVITY_DATA_DIR": str(agy_dir)}):
            _, listed = fresh.app_project("list")
            self.assertIn("projects", listed)
            self.assertIn("agy_projects", listed)
            self.assertIn("default_parent", listed)
            self.assertEqual(listed["agy_projects"][0]["project_name"], "Puff")
            self.assertEqual(listed["agy_projects"][0]["source"], "agy")

            _, opened_unbound = fresh.open(compile_if_needed=False)
            isolated_state = fresh.state(isolated=True)
            self.assertIsNone(opened_unbound["active_doc"])
            self.assertIsNone(opened_unbound["workspace_dir"])
            self.assertEqual(opened_unbound["projects"], [])
            self.assertIsNone(isolated_state["active_doc"])
            self.assertIsNone(isolated_state["workspace_dir"])
            self.assertEqual(isolated_state["projects"], [])


class IntegrationTests(TemporaryCase):
    def test_stdio_mcp_with_four_concurrent_calls_and_resource_reload(self):
        main = self.directory / "main_v2.tex"
        main.write_text(r"\documentclass{article}", encoding="utf-8")
        html = self.directory / "app.html"
        shutil.copyfile(ROOT / "dist" / "app.html", html)
        environment = dict(
            os.environ,
            LATEX_STUDIO_APP_HTML=str(html),
            LATEX_STUDIO_DATA_DIR=str(self.directory / "data"),
            LATEX_STUDIO_DISABLE_ACTIVE_DETECT="1",
        )
        stderr_path = self.directory / "stderr.txt"
        with stderr_path.open("w+b") as error_log, subprocess.Popen(
            [sys.executable, "-u", str(ROOT / "server" / "mcp_server.py")], cwd=self.directory, env=environment,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=error_log,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as process:
            def wire(number, method, params=None):
                return json.dumps({"jsonrpc": "2.0", "id": number, "method": method, "params": params or {}}).encode() + b"\n"

            def send(*requests):
                process.stdin.write(b"".join(requests))
                process.stdin.flush()

            with ThreadPoolExecutor(max_workers=1) as reader:
                def receive(count):
                    future = reader.submit(lambda: [json.loads(process.stdout.readline()) for _ in range(count)])
                    try:
                        replies = future.result(timeout=12)
                    except BaseException:
                        process.kill()
                        raise
                    self.assertTrue(all(reply["jsonrpc"] == "2.0" for reply in replies))
                    return {reply["id"]: reply for reply in replies}

                send(wire(1, "initialize", {"protocolVersion": "2025-03-26"}))
                self.assertEqual(receive(1)[1]["result"]["serverInfo"]["name"], "latex-studio")
                send(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n',
                     wire(2, "resources/list"), wire(3, "resources/read", {"uri": RESOURCE["uri"]}),
                     wire(4, "tools/list"))
                replies = receive(3)
                self.assertEqual(replies[2]["result"]["resources"], [RESOURCE])
                resource = replies[3]["result"]["contents"][0]
                self.assertEqual(resource["mimeType"], "text/html;profile=mcp-app")
                self.assertEqual(resource["text"], (ROOT / "dist" / "app.html").read_text(encoding="utf-8-sig"))
                self.assertIn('<div id="root"></div>', resource["text"])
                self.assertEqual(resource["_meta"]["ui"]["csp"]["resourceDomains"], ["data:"])
                self.assertLess(len(resource["text"].encode("utf-8")), 3_145_728)
                repo = "https://github.com/YiZhuang90/agentic-latex-studio"
                urls = set(re.findall(r"""https?://[^\s"'`<>]+""", resource["text"]))
                self.assertLessEqual(urls, {repo, repo + "/pulls", repo + "/issues/new", repo + "/compare"})
                self.assertIn(repo, urls)
                definitions = {tool["name"]: tool for tool in replies[4]["result"]["tools"]}
                self.assertEqual(len(definitions), 21)
                self.assertEqual(definitions["latex_studio_app_project"]["_meta"]["ui"]["visibility"], ["app"])
                self.assertEqual(definitions["latex_studio_app_direct_edit"]["_meta"]["ui"]["visibility"], ["app"])
                self.assertEqual(definitions["latex_studio_app_checkpoints"]["_meta"]["ui"]["visibility"], ["app"])
                self.assertEqual(definitions["latex_studio_app_prepare_superpower"]["_meta"]["ui"]["visibility"], ["app"])
                self.assertEqual(definitions["latex_studio_app_proofread"]["_meta"]["ui"]["visibility"], ["app"])
                self.assertEqual(definitions["latex_studio_app_fix_diagnostics"]["_meta"]["ui"]["visibility"], ["app"])
                self.assertEqual(definitions["latex_studio_app_export"]["_meta"]["ui"]["visibility"], ["app"])
                self.assertEqual(definitions["latex_studio_app_action"]["_meta"]["ui"]["visibility"], ["app"])
                self.assertIn("model", definitions["latex_get_audit_packet"]["_meta"]["ui"]["visibility"])
                self.assertIn("model", definitions["latex_get_proofread_chunks"]["_meta"]["ui"]["visibility"])
                self.assertIn("model", definitions["latex_publish_proofread"]["_meta"]["ui"]["visibility"])
                opener = definitions["open_latex_studio"]
                self.assertFalse(opener["inputSchema"].get("required"))
                self.assertEqual(opener["_meta"]["ui"], {"resourceUri": RESOURCE["uri"], "visibility": ["model", "app"]})
                self.assertEqual([item["type"] for item in opener["_meta"]["com.google.antigravity/ui"]["entrypoints"]],
                                 ["aux_pane", "global"])
                self.assertEqual(definitions["latex_studio_app_render_page"]["_meta"]["ui"]["visibility"], ["app"])
                calls = [
                    ("open_latex_studio", {}),
                    ("latex_studio_app_get_state", {}),
                    ("latex_studio_app_render_page", {"build_id": "missing", "page": 1}),
                    ("latex_compile", {"tex_path": 3}),
                ]
                send(*(wire(i, "tools/call", {"name": name, "arguments": args})
                       for i, (name, args) in enumerate(calls, 5)))
                replies = receive(4)
                opened = replies[5]["result"]["structuredContent"]
                self.assertEqual(opened["available_tex_files"], [str(main)])
                self.assertIsNone(opened["active_doc"])
                self.assertIn("text_layer", replies[6]["result"]["structuredContent"])
                self.assertEqual(replies[6]["result"]["structuredContent"]["backend_api_version"], 5)
                self.assertTrue(replies[7]["result"]["isError"])
                self.assertTrue(replies[8]["result"]["isError"])
                html.write_text("<!doctype html><title>Updated UI</title>", encoding="utf-8")
                send(wire(9, "resources/read", {"uri": RESOURCE["uri"]}), wire(10, "ping"))
                replies = receive(2)
                self.assertIn("Updated UI", replies[9]["result"]["contents"][0]["text"])
                self.assertEqual(replies[10]["result"], {})
            process.stdin.close()
            self.assertEqual(process.wait(timeout=8), 0)

    def test_data_directory_falls_back_for_unexpanded_config(self):
        with patch.dict(os.environ, {"LOCALAPPDATA": str(self.directory), "LATEX_STUDIO_DATA_DIR": "$" + "{PLUGIN_DATA}"}):
            self.assertEqual(data_dir(), self.directory / "latex-studio")

    def test_fast_state_path_reports_source_changes(self):
        studio = Studio(self.directory)
        self.addCleanup(studio.close)
        path = self.directory / "main.tex"
        path.write_text("initial", encoding="utf-8")
        studio.select(path, "normal")
        stamp = path.stat()
        studio.documents[path].dependencies["normal"] = {path: (stamp.st_mtime_ns, stamp.st_size)}
        with patch("server.mcp_server.discover", side_effect=AssertionError("Unexpected scan")):
            first = studio.state(since_seq=studio.seq)
            path.write_text("edited source", encoding="utf-8")
            second = studio.state(since_seq=studio.seq)
        self.assertEqual(first, {"backend_api_version": 5, "changed": False, "state_seq": studio.seq, "stale_source": False,
                                 "build_in_progress": False, "checkpoints_seq": 0,
                                 "checkpoint_head_id": None, "checkpoint_count": 0})
        self.assertTrue(second["stale_source"])
        external = Checkpoints(self.directory).record(path)
        third = studio.state(since_seq=studio.seq, since_checkpoints_seq=first["checkpoints_seq"])
        self.assertTrue(third["changed"])
        self.assertEqual(third["checkpoints_seq"], 1)
        self.assertEqual(third["checkpoint_head_id"], external["id"])
        self.assertEqual(third["checkpoint_count"], 1)

    def test_stdio_mcp_roots_list_and_meta_workspace_isolation(self):
        other_project = self.directory / "OtherPaper"
        other_project.mkdir()
        other_main = other_project / "other.tex"
        other_main.write_text(r"\documentclass{article}", encoding="utf-8")
        ProjectRegistry(self.directory / "data").write_manifest(other_project, other_main)
        (self.directory / "data" / "session.json").write_text(json.dumps({
            "docs": {str(other_main): {"snapshots": {}, "target_journal": "JFM"}}
        }), encoding="utf-8")

        project_a = self.directory / "Project Alpha"
        project_a.mkdir()
        main_a = project_a / "paper.tex"
        main_a.write_text(r"\documentclass{article}", encoding="utf-8")
        ProjectRegistry(self.directory / "data").write_manifest(project_a, main_a)

        project_b = self.directory / "Project Beta"
        project_b.mkdir()
        (project_b / "beta.tex").write_text(r"\documentclass{article}", encoding="utf-8")

        plugin_dir = self.directory / ".gemini" / "config" / "plugins" / "latex-studio"
        plugin_dir.mkdir(parents=True)

        # Verify Windows file:// URI parsing cleanly converts /D:/... -> D:\...
        self.assertEqual(_uri_or_path_to_dir(project_a.as_uri()), project_a.resolve())
        if os.name == "nt":
            drive_uri = "file:///" + str(project_a).replace("\\", "/")
            self.assertEqual(_uri_or_path_to_dir(drive_uri), project_a.resolve())

        html = self.directory / "app.html"
        shutil.copyfile(ROOT / "dist" / "app.html", html)
        environment = dict(os.environ, LATEX_STUDIO_APP_HTML=str(html),
                           LATEX_STUDIO_DATA_DIR=str(self.directory / "data"))
        stderr_path = self.directory / "stderr_roots.txt"
        with stderr_path.open("w+b") as error_log, subprocess.Popen(
            [sys.executable, "-u", str(ROOT / "server" / "mcp_server.py")], cwd=ROOT, env=environment,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=error_log,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ) as process:
            def send(obj):
                process.stdin.write(json.dumps(obj).encode("utf-8") + b"\n")
                process.stdin.flush()

            with ThreadPoolExecutor(max_workers=1) as reader:
                def next_msg():
                    future = reader.submit(process.stdout.readline)
                    try:
                        line = future.result(timeout=10)
                    except BaseException:
                        process.kill()
                        raise
                    self.assertTrue(line, "Unexpected EOF from mcp_server")
                    return json.loads(line)

                def wait_reply(target_id, roots_payload=None):
                    seen_roots_queries = 0
                    while True:
                        msg = next_msg()
                        if "method" in msg and "id" in msg:
                            self.assertEqual(msg["method"], "roots/list")
                            seen_roots_queries += 1
                            send({"jsonrpc": "2.0", "id": msg["id"], "result": {"roots": roots_payload or []}})
                            continue
                        if msg.get("id") == target_id:
                            return msg, seen_roots_queries

                send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
                    "protocolVersion": "2025-03-26",
                    "capabilities": {"roots": {"listChanged": True}},
                }})
                init_reply, _ = wait_reply(1)
                self.assertEqual(init_reply["result"]["serverInfo"]["name"], "latex-studio")
                send({"jsonrpc": "2.0", "method": "notifications/initialized"})

                # Single unambiguous non-excluded root auto-mounts project_a and excludes OtherPaper.
                send({"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {
                    "name": "open_latex_studio",
                    "arguments": {"compile_if_needed": False},
                }})
                opened_reply, roots_count = wait_reply(2, [
                    {"uri": plugin_dir.as_uri()},
                    {"uri": ROOT.as_uri()},
                    {"uri": project_a.as_uri()},
                ])
                self.assertEqual(roots_count, 1)
                opened = opened_reply["result"]["structuredContent"]
                self.assertEqual(opened["workspace_dir"], str(project_a))
                self.assertEqual(opened["active_doc"]["tex_path"], str(main_a))
                self.assertEqual([p["project_dir"] for p in opened["projects"]], [str(project_a)])

                # Invalidate roots cache via notification, then return 2 valid roots -> must not guess or leak!
                send({"jsonrpc": "2.0", "method": "notifications/roots/list_changed"})
                send({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {
                    "name": "latex_studio_app_get_state",
                    "arguments": {"isolated": True},
                }})
                multi_reply, roots_count = wait_reply(3, [
                    {"uri": project_a.as_uri()},
                    {"uri": project_b.as_uri()},
                ])
                self.assertEqual(roots_count, 1)
                multi_state = multi_reply["result"]["structuredContent"]
                self.assertIsNone(multi_state["workspace_dir"])
                self.assertIsNone(multi_state["active_doc"])
                self.assertEqual(multi_state["projects"], [])

                # Defensive _meta workspace hint resolves project_a cleanly even with multi-root client.
                send({"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {
                    "name": "open_latex_studio",
                    "arguments": {"compile_if_needed": False},
                    "_meta": {"workspaceDir": str(project_a)},
                }})
                meta_reply, roots_count = wait_reply(4)
                self.assertEqual(roots_count, 0)
                meta_state = meta_reply["result"]["structuredContent"]
                self.assertEqual(meta_state["workspace_dir"], str(project_a))
                self.assertEqual(meta_state["active_doc"]["tex_path"], str(main_a))
                self.assertEqual([p["project_dir"] for p in meta_state["projects"]], [str(project_a)])
            process.stdin.close()
            self.assertEqual(process.wait(timeout=8), 0)

    def test_powershell_installer_parses(self):
        shell = shutil.which("powershell") or shutil.which("pwsh")
        self.assertIsNotNone(shell, "PowerShell is needed to validate the Windows installer")
        result = run_tool([shell, "-NoProfile", "-NonInteractive", "-Command",
                           "$tokens = $null; $errors = $null; "
                           "[void][System.Management.Automation.Language.Parser]::ParseFile("
                           "(Join-Path (Get-Location) 'install_plugin.ps1'), [ref]$tokens, [ref]$errors); "
                           "if ($errors.Count) { $errors | Out-String | Write-Error; exit 1 }"], cwd=ROOT, timeout=15)
        self.assertEqual(result.returncode, 0, result.stderr.decode(errors="replace"))


if __name__ == "__main__":
    unittest.main()
