"""Open an offline browser reader without launching the converter window."""

import argparse
from pathlib import Path

from sota_folio.reader.server import BrowserReader


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("book", type=Path, nargs="?", help="EPUB, AZW3, or unencrypted KFX to open")
    args = parser.parse_args(argv)
    reader = BrowserReader()
    try:
        reader.open(args.book)
        input("Sota Folio Reader is open. Press Enter or Ctrl+C here to stop it.\n")
    except (KeyboardInterrupt, EOFError):
        pass
    except (OSError, ValueError) as error:
        parser.exit(1, f"Sota Folio Reader: {error}\n")
    finally:
        reader.close()


if __name__ == "__main__":
    main()
