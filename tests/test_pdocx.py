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
import xml.etree.ElementTree as ET
import zipfile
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


class JapaneseFontTest(unittest.TestCase):
    w = "{" + viewer["WORD"] + "}"

    def document(self, body):
        return (f'<w:document xmlns:w="{viewer["WORD"]}" xmlns:extra="urn:extra" '
                f'xmlns:mc="urn:compat" mc:Ignorable="extra"><w:body>{body}'
                '</w:body></w:document>').encode()

    def styles(self, body):
        return f'<w:styles xmlns:w="{viewer["WORD"]}">{body}</w:styles>'.encode()

    def fallback(self, doc, styles, installed=(), font_table=None):
        names = None if installed is None else {
            viewer["font_key"](s) for s in (*installed, viewer["MINCHO"], viewer["GOTHIC"])}
        parts = viewer["japanese_font_parts"]
        with zipfile.ZipFile(io.BytesIO(), "w") as archive:
            archive.writestr("word/document.xml", doc)
            archive.writestr("word/styles.xml", styles)
            if font_table:
                archive.writestr("word/fontTable.xml", font_table)
            with mock.patch.dict(parts.__globals__, installed_fonts=lambda: names):
                updates, self.changes = parts(archive)
            return updates.get("word/document.xml")

    def test_language_detection(self):
        for text in ("日本語の文章です", "カタカナ", "ﾃｽﾄ"):
            self.assertTrue(viewer["looks_japanese"](text))
        for text in ("", "漢字文章", "这是中文的文章", "한글 문서", "English", "中文" * 40 + "テスト"):
            self.assertFalse(viewer["looks_japanese"](text))

    def test_pandoc_defaults_and_styles(self):
        doc = self.document("""
            <w:p><w:pPr><w:pStyle w:val="Heading1"/></w:pPr><w:r><w:t>見出し</w:t></w:r></w:p>
            <w:p><w:r><w:rPr><w:rFonts w:ascii="Aptos" w:hint="eastAsia"
              w:eastAsiaTheme="minorEastAsia"/><w:b/></w:rPr><w:t>日本語の本文です。</w:t></w:r>
            <w:r><w:t>ABC</w:t></w:r></w:p>""")
        styles = self.styles("""
            <w:docDefaults><w:rPrDefault><w:rPr><w:lang w:eastAsia="zh-CN"/>
              <w:rFonts w:eastAsiaTheme="minorEastAsia"/></w:rPr></w:rPrDefault></w:docDefaults>
            <w:style w:styleId="Heading1"><w:rPr>
              <w:rFonts w:eastAsiaTheme="majorEastAsia"/></w:rPr></w:style>""")
        updated = self.fallback(doc, styles)
        self.assertEqual(self.changes, {("", viewer["GOTHIC"]), ("", viewer["MINCHO"])})
        self.assertIn(b'xmlns:extra="urn:extra"', updated)
        root = ET.fromstring(updated)
        title, body = root.iter(self.w + "rFonts")
        self.assertEqual(title.get(self.w + "eastAsia"), "Hiragino Sans")
        self.assertEqual(body.get(self.w + "eastAsia"), "Hiragino Mincho ProN")
        self.assertEqual(body.get(self.w + "ascii"), "Aptos")
        self.assertEqual(body.get(self.w + "hint"), "eastAsia")
        self.assertNotIn(self.w + "eastAsiaTheme", body.attrib)
        self.assertIsNotNone(root.find(".//" + self.w + "b"))
        self.assertIsNone(self.fallback(updated, styles))

    def test_respect_named_fonts(self):
        styles = self.styles("""
            <w:style w:styleId="Base"><w:rPr><w:rFonts w:eastAsia="游明朝"/></w:rPr></w:style>
            <w:style w:styleId="Derived"><w:basedOn w:val="Base"/></w:style>
            <w:style w:styleId="Em"><w:rPr><w:rFonts w:eastAsia="メイリオ"/></w:rPr></w:style>""")
        doc = self.document("""
            <w:p><w:pPr><w:pStyle w:val="Derived"/></w:pPr>
              <w:r><w:t>継承されたフォント</w:t></w:r></w:p>
            <w:p><w:r><w:rPr><w:rStyle w:val="Em"/></w:rPr><w:t>文字スタイル</w:t></w:r>
              <w:r><w:rPr><w:rFonts w:eastAsia="Osaka"/></w:rPr><w:t>直接指定</w:t></w:r>
              <w:r><w:t>指定なし</w:t></w:r></w:p>""")
        root = ET.fromstring(self.fallback(doc, styles, installed=("Yu Mincho", "Meiryo")))
        runs = list(root.iter(self.w + "r"))
        self.assertEqual([next((f.get(self.w + "eastAsia") for f in r.iter(self.w + "rFonts")), None)
                          for r in runs], [None, None, "Osaka", "Hiragino Mincho ProN"])
        defaults = self.styles("""<w:docDefaults><w:rPrDefault><w:rPr>
            <w:rFonts w:eastAsia="游明朝"/></w:rPr></w:rPrDefault></w:docDefaults>""")
        self.assertIsNone(self.fallback(doc, defaults, installed=("游明朝", "メイリオ")))
        self.assertFalse(self.changes)

    def test_missing_font_aliases(self):
        serif = ["ＭＳ 明朝", "MS明朝", "ms mincho", "ＭＳ Ｐ明朝", "MS PMincho", "游明朝", "YuMincho"]
        sans = ["ＭＳ ゴシック", "MS Gothic", "MS Pゴシック", "MS PGothic",
                "メイリオ", "Meiryo", "游ゴシック", "Yu Gothic"]
        body = "".join(f'<w:r><w:rPr><w:rFonts w:eastAsia="{face}" w:ascii="Arial"/></w:rPr>'
                       '<w:t>日本語</w:t></w:r>' for face in serif + sans)
        result = self.fallback(self.document(f"<w:p>{body}</w:p>"), self.styles(""))
        fonts = list(ET.fromstring(result).iter(self.w + "rFonts"))
        self.assertEqual([f.get(self.w + "eastAsia") for f in fonts],
                         [viewer["MINCHO"]] * len(serif) + [viewer["GOTHIC"]] * len(sans))
        self.assertTrue(all(f.get(self.w + "ascii") == "Arial" for f in fonts))
        self.assertEqual(len(self.changes), 7)

    def test_fallback_precedence(self):
        doc = self.document("""
          <w:p><w:r><w:t>文書の既定</w:t></w:r>
            <w:r><w:rPr><w:rFonts w:eastAsia="Osaka"/></w:rPr><w:t>直接指定</w:t></w:r></w:p>
          <w:p><w:pPr><w:pStyle w:val="Derived"/></w:pPr>
            <w:r><w:t>段落スタイル</w:t></w:r>
            <w:r><w:rPr><w:rStyle w:val="Em"/></w:rPr><w:t>文字スタイル</w:t></w:r></w:p>""")
        styles = self.styles("""
          <w:docDefaults><w:rPrDefault><w:rPr>
            <w:rFonts w:eastAsia="MS Mincho"/></w:rPr></w:rPrDefault></w:docDefaults>
          <w:style w:styleId="Base"><w:rPr><w:rFonts w:eastAsia="游ゴシック"/></w:rPr></w:style>
          <w:style w:styleId="Derived"><w:basedOn w:val="Base"/></w:style>
          <w:style w:styleId="Em"><w:rPr><w:rFonts w:eastAsia="游明朝"/></w:rPr></w:style>""")
        root = ET.fromstring(self.fallback(doc, styles, installed=("Yu Mincho",)))
        self.assertEqual([f.get(self.w + "eastAsia") for f in root.iter(self.w + "rFonts")],
                         [viewer["MINCHO"], "Osaka", viewer["GOTHIC"]])
        self.assertEqual(self.changes, {("MS Mincho", viewer["MINCHO"]), ("Yu Gothic", viewer["GOTHIC"])})

    def test_embedded_and_installed_fonts(self):
        doc = self.document('<w:p><w:r><w:rPr><w:rFonts w:eastAsia="MS Mincho"/></w:rPr>'
                            '<w:t>これは本文です</w:t></w:r></w:p>')
        table = (f'<w:fonts xmlns:w="{viewer["WORD"]}"><w:font w:name="ＭＳ 明朝">'
                 '<w:embedRegular/></w:font></w:fonts>')
        self.assertIsNone(self.fallback(doc, self.styles(""), font_table=table))
        self.assertFalse(self.changes)
        self.assertIsNone(self.fallback(doc, self.styles(""), installed=("ＭＳ 明朝",)))
        self.assertFalse(self.changes)
        self.assertIsNone(self.fallback(doc, self.styles(""), installed=None))
        self.assertFalse(self.changes)

    def test_warning(self):
        with mock.patch("sys.stderr", new_callable=io.StringIO) as err:
            self.assertEqual(viewer["font_warning"](set()), "")
            self.assertFalse(err.getvalue())
            notice = viewer["font_warning"]({("MS Mincho", viewer["MINCHO"]), ("", viewer["GOTHIC"])})
            self.assertEqual(err.getvalue().count("警告"), 1)
            self.assertIn("ＭＳ 明朝 → Hiragino Mincho ProN", err.getvalue())
            self.assertIn("未指定 → Hiragino Sans", err.getvalue())
        status = viewer["status"](View(1, "page"), 2, SIZE, 10, 10, 10, 10, "light", notice)
        self.assertIn(b"! auto font: Hiragino Mincho/Sans", status)

    def test_conversion_copy(self):
        with tempfile.TemporaryDirectory() as directory, mock.patch.object(sys, "platform", "darwin"):
            src, dst = (Path(directory) / f for f in ("source.docx", "input.docx"))
            for text, change in [("没有日语假名", False), ("かなを含む文章", True)]:
                with zipfile.ZipFile(src, "w") as z:
                    z.writestr("word/document.xml", self.document(f"<w:p><w:r><w:t>{text}</w:t></w:r></w:p>"))
                    z.writestr("word/header1.xml", self.document("<w:p><w:r><w:t>表題</w:t></w:r></w:p>"))
                    z.writestr("word/media/photo.png", b"image")
                before = src.read_bytes()
                viewer["prepare_docx"](src, dst)
                self.assertEqual(src.read_bytes(), before)
                self.assertEqual(dst.read_bytes() != before, change)
                with zipfile.ZipFile(dst) as z:
                    self.assertEqual(z.read("word/media/photo.png"), b"image")
                    for part in ("word/document.xml", "word/header1.xml"):
                        self.assertEqual(b"Hiragino" in z.read(part), change)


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
        if b"! auto font" in first:
            self.assertEqual(first.count("警告".encode()), 1)
        one = image(first)
        self.assertEqual(one[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(struct.unpack(">II", one[16:24])[1], 960)
        second = frame(b"\x1b[C")
        self.assertIn(b" 2/", second)
        self.assertNotIn("警告".encode(), second)
        self.assertEqual(b"! auto font" in first, b"! auto font" in second)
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
