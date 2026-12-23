"""PinDown: download big files with your computer and Android phone together.

    python pindown.py                 open the window
    python pindown.py LINK            download from the command line (see --help)
"""
import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()        # the built program also starts itself to read RAR and 7z (app/archive.py)
    if len(sys.argv) > 1 and sys.argv[1:] != ["--background"]:
        from app.cli import main
    else:
        from app.window import run as main
    sys.exit(main())
