"""Run with python3 -m unittest discover -s tests. Set PDOCX_TEST_FILE for the PTY test."""
import base64
import fcntl
import io
import os
from pathlib import Path
import pty
import re
import runpy
import select
import shutil
import struct
import subprocess
import sys
import tempfile
import termios
import time
import unittest
from unittest import mock

CLI = Path(__file__).resolve().parents[1] / "pdocx"
viewer = runpy.run_path(str(CLI))
View, Screen = viewer["View"], viewer["Screen"]
A4 = (595.3, 841.9)
SIZE = Screen(100, 30, 16, 32)


def image(frame):
    chunks = re.findall(rb"\x1b_G[^;]*m=([01]);([^\x1b]*)\x1b\\", frame)
    assert chunks and chunks[-1][0] == b"0"
    assert all(flag == b"1" for flag, _ in chunks[:-1])
    assert all(len(chunk) <= 4096 for _, chunk in chunks)
    return base64.b64decode(b"".join(chunk for _, chunk in chunks), validate=True)


class ViewerTest(unittest.TestCase):
    def test_original_colors(self):
        self.assertEqual(viewer["themed_png"](b"original", "light"), b"original")

    @unittest.skipUnless(viewer["Image"], "Pillow required")
    def test_palette(self):
        Image = viewer["Image"]
        page = Image.new("RGB", (4, 1))
        page.putdata([(255, 255, 255), (0, 0, 0), (0, 64, 255), (230, 0, 10)])
        buf = io.BytesIO()
        page.save(buf, "PNG")
        for name in ("dark", "sepia"):
            palette = viewer["PALETTES"][name]
            with Image.open(io.BytesIO(viewer["themed_png"](buf.getvalue(), name))) as result:
                self.assertEqual(result.size, page.size)
                paper, ink, blue, red = (result.getpixel((i, 0)) for i in range(4))
                self.assertEqual(bytes(paper).hex(), palette.paper)
                self.assertEqual(bytes(ink).hex(), palette.ink)
                self.assertGreater(blue[2], blue[0])
                self.assertGreater(red[0], red[2])

    @unittest.skipUnless(viewer["Image"], "Pillow required")
    def test_system_theme(self):
        with mock.patch.object(sys, "platform", "darwin"), mock.patch("subprocess.run") as read:
            read.return_value.stdout = b"Dark\n"
            self.assertEqual(viewer["system_theme"](), "dark")
            read.return_value.stdout = b""
            self.assertEqual(viewer["system_theme"](), "light")
            read.side_effect = OSError()
            self.assertEqual(viewer["system_theme"](), "light")

    def test_live_system_change(self):
        show = viewer["show"]
        write = mock.Mock()
        with mock.patch.dict(show.__globals__, screen=lambda: SIZE, write=write,
                             system_theme=mock.Mock(side_effect=["light", "dark"]),
                             page_renderer=lambda pdf, pages: lambda p, w, h, theme: theme.encode()), \
                mock.patch("time.monotonic", side_effect=[0, 0, 1, 4, 4]), \
                mock.patch("termios.tcgetattr"), mock.patch("tty.setraw"), \
                mock.patch("termios.tcsetattr"), mock.patch("os.read", return_value=b"q"), \
                mock.patch("select.select", side_effect=[([], [], []), ([], [], []), ([0], [], [])]):
            show(None, [A4], View(1, "page"))
        frames = [call.args[0] for call in write.call_args_list if b"a=t" in call.args[0]]
        self.assertEqual([image(frame) for frame in frames], [b"light", b"dark"])

    @unittest.skipUnless(viewer["Image"] and shutil.which("rsvg-convert"), "Pillow and librsvg required")
    def test_photo_mask_and_theme_switch(self):
        Image = viewer["Image"]

        def uri(image):
            buf = io.BytesIO()
            image.save(buf, "PNG")
            return "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()

        tones = bytes((i * i + 17 * i) % 256 for i in range(256))
        photo = uri(Image.frombytes("L", (16, 16), tones))
        chart = uri(Image.new("RGB", (16, 16), "blue"))
        self.assertFalse(viewer["looks_like_photo"](uri(Image.linear_gradient("L"))))
        svg = f"""<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink">
          <defs>
            <image id="p" width="16" height="16" xlink:href="{photo}"/>
            <image id="c" width="16" height="16" xlink:href="{chart}"/>
            <clipPath id="crop"><rect width="12" height="16"/></clipPath>
          </defs>
          <g clip-path="url(#crop)"><use xlink:href="#p"/></g>
          <use x="16" xlink:href="#c"/>
          <rect x="1" y="1" width="4" height="4" fill="red"/>
        </svg>""".encode()
        page = Image.new("RGB", (64, 32), (60, 90, 160))
        buf = io.BytesIO()
        page.save(buf, "PNG")
        real_run = viewer["run"]

        def run(name, *args, **kwargs):
            return svg if name == "pdftocairo" else real_run(name, *args, **kwargs)

        renderer = viewer["page_renderer"]
        tools = mock.Mock(side_effect=run)
        with mock.patch.dict(renderer.__globals__, run=tools,
                             render=mock.Mock(return_value=buf.getvalue())):
            draw = renderer("sample.pdf", [(32, 16)])
            self.assertEqual(draw(1, 64, 32, "light"), buf.getvalue())
            tools.assert_not_called()
            for theme in ("dark", "sepia"):
                with Image.open(io.BytesIO(draw(1, 64, 32, theme))) as result:
                    self.assertEqual(result.getpixel((15, 15)), page.getpixel((15, 15)))
                    for point in [(5, 5), (29, 15), (45, 15)]:  # overlay, crop, chart
                        self.assertNotEqual(result.getpixel(point), page.getpixel(point))
            self.assertEqual(tools.call_count, 2)

    def test_graphics(self):
        for n in (1, 3072, 3073, 9000):
            data = os.urandom(n)
            self.assertEqual(image(viewer["upload"](data)), data)

    def test_keys(self):
        seq = b"n\033[D\033[6~\033[<65;30;30M\033OAq"
        self.assertEqual(list(viewer["keys"](seq)), ["n", "left", "pgdn", "wheel_down", "up", "q"])

    def test_wheel_momentum_stops_at_edges(self):
        pages = [A4] * 3
        v = View(2, "width")
        _, h, _, _, _, ch = v.layout(SIZE, A4)
        for code, start, edge, target in [(65, h - ch - 10, h - ch, 3), (64, 10, 0, 1)]:
            v = View(2, "width", y=start)
            event, = viewer["keys"](f"\033[<{code};30;30M".encode())
            with mock.patch("time.monotonic") as clock:
                for tick in range(10):
                    clock.return_value = tick * 0.1
                    v.move(event, SIZE, pages)
                    v.layout(SIZE, A4)
                    self.assertEqual((v.page, v.y), (2, edge))
                clock.return_value = 1.5
                v.move(event, SIZE, pages)
                self.assertEqual(v.page, target)

    def test_wheel_on_fitted_page_and_keyboard(self):
        v = View(1, "page")
        pages = [A4] * 4
        with mock.patch("time.monotonic", return_value=1.0):
            for key in viewer["keys"](b"\033[<65;30;30M" * 5):
                v.move(key, SIZE, pages)
            self.assertEqual(v.page, 2)
            v.move("down", SIZE, pages)
            self.assertEqual(v.page, 3)

    def test_fit_and_pan(self):
        v = View(1, "page")
        for box in (A4, A4[::-1]):
            w, h, cols, rows, cw, ch = v.layout(SIZE, box)
            self.assertEqual((w, h), (cw, ch))
            self.assertAlmostEqual(w / h, box[0] / box[1], places=2)
            self.assertLessEqual(cols, SIZE.cols)
            self.assertLessEqual(rows, SIZE.rows)
        v.move("w", SIZE, [A4])
        self.assertEqual(v.layout(SIZE, A4)[0], 1600)
        v.move("down", SIZE, [A4])
        self.assertGreater(v.y, 0)
        v.move("+", SIZE, [A4])
        self.assertGreater(v.x, 0)
        v.move("-", SIZE, [A4])
        self.assertEqual((v.x, v.y), (0, 96))
        v.move("f", SIZE, [A4])
        self.assertEqual((v.x, v.y), (0, 0))

    def test_pages(self):
        v = View(1, "width")
        for key in ("up", " ", " "):
            v.move(key, SIZE, [A4, A4])
            self.assertEqual(v.page, 1)
        v.move(" ", SIZE, [A4, A4])
        self.assertEqual((v.page, v.y), (2, 0))
        v.move("up", SIZE, [A4, A4])
        _, h, _, _, _, ch = v.layout(SIZE, A4)
        self.assertEqual((v.page, v.y), (1, h - ch))

    def test_invalid_docx(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "invalid.docx"
            source.write_bytes(b"invalid")
            with self.assertRaises(viewer["ViewerError"]):
                viewer["convert"](source, Path(directory))
            self.assertEqual(source.read_bytes(), b"invalid")


@unittest.skipUnless(os.getenv("PDOCX_TEST_FILE"), "set PDOCX_TEST_FILE to a multi-page portrait DOCX")
class TerminalTest(unittest.TestCase):
    def test_viewer(self):
        source = Path(os.environ["PDOCX_TEST_FILE"]).resolve()
        before = source.read_bytes()
        master, slave = pty.openpty()
        self.addCleanup(os.close, master)
        self.addCleanup(os.close, slave)
        attrs = termios.tcgetattr(slave)

        def resize(cols):
            winsize = struct.pack("HHHH", 31, cols, cols * 16, 31 * 32)
            fcntl.ioctl(slave, termios.TIOCSWINSZ, winsize)

        resize(100)
        env = dict(os.environ, TERM_PROGRAM="ghostty", TMUX="", STY="", PDOCX_THEME="light")
        proc = subprocess.Popen([sys.executable, CLI, source], stdin=slave, stdout=slave,
                                stderr=slave, env=env)
        self.addCleanup(proc.wait, 5)
        self.addCleanup(proc.terminate)

        def frame(key=b"", end=b"\x1b[?2026l"):
            if key:
                os.write(master, key)
            buf = bytearray()
            deadline = time.monotonic() + 100
            while end not in buf:
                if time.monotonic() > deadline or proc.poll() is not None:
                    self.fail(f"viewer stopped or timed out: {buf[-250:]!r}")
                if select.select([master], [], [], 0.3)[0]:
                    buf.extend(os.read(master, 65536))
            return bytes(buf)

        first = frame()
        self.assertIn(b" 1/", first)
        one = image(first)
        self.assertEqual(one[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(struct.unpack(">II", one[16:24])[1], 960)
        second = frame(b"\x1b[C")
        self.assertIn(b" 2/", second)
        self.assertNotEqual(one, image(second))
        self.assertEqual(one, image(frame(b"p")))
        self.assertIn(b"width 100%", frame(b"w"))
        wheel = b"\x1b[<65;30;30M"
        bottom = frame(wheel * 25)
        self.assertIn(b" 1/", bottom)
        self.assertIn(b"Y 100%", bottom)
        os.write(master, wheel * 3)
        self.assertFalse(select.select([master], [], [], viewer["WHEEL_PAUSE"] + 0.1)[0])
        self.assertIn(b" 2/", frame(wheel))
        self.assertIn(b" 1/", frame(b"p"))
        scroll = frame(b"\x1b[B")
        self.assertIn(b",y=96,", scroll)
        self.assertNotIn(b"a=t", scroll)
        if viewer["Image"]:
            dark = frame(b"t")
            self.assertIn(b"width 100%  Y ", dark)
            self.assertIn(b",y=96,", dark)
            self.assertIn(b"  dark ", dark)
            sepia = frame(b"t")
            self.assertIn(b"  sepia ", sepia)
            self.assertNotEqual(image(dark), image(sepia))
            self.assertIn(b"  auto/", frame(b"a"))
        self.assertIn(b"width 125%", frame(b"+"))
        resize(80)
        self.assertIn(b"c=80,", frame())
        self.assertIn(b"?25h", frame(b"q", b"\x1b[?1049l"))
        self.assertEqual(proc.wait(timeout=5), 0)
        self.assertEqual(attrs, termios.tcgetattr(slave))
        self.assertEqual(before, source.read_bytes())
