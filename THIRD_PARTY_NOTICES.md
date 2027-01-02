# Third-Party Notices

The Windows and Linux downloads include these projects. Their licenses apply to
their own files, and UsageLoop's MIT License applies to the rest.

| Project | License | Source |
| --- | --- | --- |
| Qt 6 and PySide6 (Qt for Python) | [LGPL 3.0](https://www.gnu.org/licenses/lgpl-3.0.html) | [code.qt.io](https://code.qt.io/cgit/) |
| Python | [PSF License](https://docs.python.org/3/license.html) | [python.org](https://www.python.org/downloads/source/) |
| OpenSSL | [Apache 2.0](https://openssl-library.org/source/license/) | [openssl-library.org](https://openssl-library.org/source/) |
| Mesa and LLVM, in Qt's `opengl32sw.dll` (Windows only) | [MIT](https://docs.mesa3d.org/license.html) and [NCSA](https://releases.llvm.org/3.6.2/LICENSE.TXT) | [mesa3d.org](https://www.mesa3d.org/), [llvm.org](https://llvm.org/) |
| ICU, which comes with Qt (Linux only) | [Unicode License](https://www.unicode.org/license.txt) | [github.com/unicode-org/icu](https://github.com/unicode-org/icu) |
| PyInstaller's launcher | [GPL 2.0 with an exception for apps it packages](https://pyinstaller.org/en/stable/license.html) | [pyinstaller.org](https://pyinstaller.org/) |

From 1.8.2, the full license texts are in the app's `_internal/licenses` folder.
`Python-components.txt` there covers the smaller libraries that come with Python.
Qt lists the ones inside it at
[Licenses Used in Qt](https://doc.qt.io/qt-6/licenses-used-in-qt.html).

UsageLoop uses Qt and PySide6 unmodified, as separate library files in the
`_internal` folder. You can replace them with your own compatible build.

### Linux system libraries

The Linux download also carries shared libraries copied unchanged from the
Ubuntu 24.04 packages on the build machine, so the app runs on desktops that
don't have them. Each keeps its own license, and each is a separate file in
`_internal` that you can replace with your own compatible build. The copyright
file from every one of those packages is in `_internal/licenses/ubuntu`, with the
details this summary leaves out. Ubuntu publishes the source of every package at [packages.ubuntu.com](https://packages.ubuntu.com/noble/) (search by library).

| Libraries | License |
| --- | --- |
| GTK 3, GDK, GDK-Pixbuf, ATK, AT-SPI, GLib, Pango, libthai, libdatrie, FriBidi, libgcrypt, libgpg-error, libsystemd, libblkid, libmount, keyutils | LGPL 2.0 or 2.1, or later |
| Cairo | LGPL 2.1 or MPL 1.1 |
| Graphite2 | LGPL 2.1 or later, MPL 1.1, or GPL 2.0 or later |
| GCC runtime (libstdc++, libgcc_s) | GPL 3.0 with the GCC Runtime Library Exception |
| D-Bus | AFL 2.1, or GPL 2.0 or later |
| X11 and XCB libraries, xkbcommon, libepoxy, libffi, HarfBuzz, Pixman, Brotli, libgbm (Mesa), Kerberos and com_err | MIT and similar |
| libbsd, libmd, libcap, libuuid, PCRE2, lz4, zstd, bzip2 | BSD and similar |
| libjpeg-turbo | IJG, BSD and zlib licenses. This software is based in part on the work of the Independent JPEG Group. |
| liblzma (xz), libselinux | Public domain |

The Linux download leaves out fontconfig, FreeType, Expat, zlib and libpng and uses
the host's own copies, which Linux desktops have. Versions 1.8.2 and 1.8.3
left out only the first two.

## CCLimitPing

Codex Window Sentinel's earlier interactive trigger strategy and bounded
quiet-period shutdown behavior were adapted from CCLimitPing by wavever. That
code was removed on 2026-08-30 when the trigger moved to the Codex app-server
protocol (see `docs/TUI_TRIGGER_POSTMORTEM.md`). The weekly-protection threshold
and the general idea of triggering a window with one minimal request through the
vendor's own CLI remain influenced by that project, so the notice stands:

https://github.com/wavever/CCLimitPing

CCLimitPing is licensed under the MIT License:

```text
MIT License

Copyright (c) 2026 wavever

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```
