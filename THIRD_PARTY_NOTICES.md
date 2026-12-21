# Third-Party Notices

The Windows and Linux downloads include these projects. Their licenses apply to
their own files, and UsageLoop's MIT License applies to the rest.

| Project | License | Source |
| --- | --- | --- |
| Qt 6 and PySide6 (Qt for Python) | [LGPL 3.0](https://www.gnu.org/licenses/lgpl-3.0.html) | [code.qt.io](https://code.qt.io/cgit/) |
| Python | [PSF License](https://docs.python.org/3/license.html) | [python.org](https://www.python.org/downloads/source/) |
| OpenSSL | [Apache 2.0](https://openssl-library.org/source/license/) | [openssl-library.org](https://openssl-library.org/source/) |
| PyInstaller's launcher | [GPL 2.0 with an exception for apps it packages](https://pyinstaller.org/en/stable/license.html) | [pyinstaller.org](https://pyinstaller.org/) |

UsageLoop uses Qt and PySide6 unmodified, as separate library files in the
`_internal` folder. You can replace them with your own compatible build. On Linux
they come with ICU, under the
[Unicode License](https://www.unicode.org/license.txt).
Python's license page also lists the smaller libraries that come with it.

### Linux system libraries

The Linux download also carries shared libraries copied unchanged from the
Ubuntu 24.04 packages on the build machine, so the app runs on desktops that
don't have them. Each keeps its own license, and each is a separate file in
`_internal` that you can replace with your own compatible build. Ubuntu
publishes the source of every package at
[packages.ubuntu.com](https://packages.ubuntu.com/noble/) (search by library).

| Libraries | License |
| --- | --- |
| GTK 3, GDK, GDK-Pixbuf, ATK, AT-SPI, GLib, Pango, Cairo, Graphite2, libthai, libdatrie, FriBidi, libgcrypt, libgpg-error, libsystemd, libblkid, libmount, libselinux* | LGPL 2.0 or 2.1, or later (Cairo and Graphite2 also offer MPL; *libselinux: public domain) |
| GCC runtime (libstdc++, libgcc_s) | GPL 3.0 with the GCC Runtime Library Exception |
| X11 and XCB libraries, xkbcommon, libepoxy, libffi, Expat, HarfBuzz, Pixman, libbsd, libmd, Kerberos (krb5, k5crypto, com_err), keyutils*, libcap, libuuid | MIT or BSD style (*keyutils: LGPL 2.1) |
| D-Bus | AFL 2.1 or GPL 2.0 |
| zlib, bzip2, libpng, libjpeg-turbo, xz, lz4, zstd, Brotli, PCRE2, libgbm (Mesa) | zlib, BSD or MIT style |

From 1.8.2 the Linux download leaves out fontconfig and FreeType and uses the
host's own copies, which every Linux desktop has.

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
