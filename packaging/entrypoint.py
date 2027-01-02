"""Absolute-import entry point for PyInstaller's script execution mode."""

from sentinel.host import restore_library_path

# Before Qt or anything else can start another program.
restore_library_path()

from sentinel.app import main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main())
