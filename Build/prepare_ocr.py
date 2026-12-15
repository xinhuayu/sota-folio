"""Prepare the offline Windows x64 OCR pack. Only the build step uses the network."""
import argparse
from hashlib import file_digest
import json
from pathlib import Path
import shutil
import sys
import tempfile
from urllib.request import urlopen
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from sota_folio.pdf.paddle_worker import HASHES, PACK


def fetch(url, dest, expected):
    with urlopen(url, timeout=120) as remote, dest.open("xb") as output:
        shutil.copyfileobj(remote, output)
    verify(dest, expected)


def verify(file, expected):
    with file.open("rb") as src:
        if file_digest(src, "sha256").hexdigest() != expected:
            raise ValueError(f"Unexpected SHA-256 for {file.name}")


def prepare(target):
    if target.exists():
        for name, checksum in HASHES.items():
            verify(target / name, checksum)
        if not all((target / "lib" / name).is_dir() for name in ("cv2", "numpy", "onnxruntime", "pyclipper")):
            raise ValueError("Incomplete OCR runtime. Move it aside and run setup again.")
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    wheels = json.loads(Path(__file__).with_name("ocr-wheels.json").read_text("utf8"))
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        work = Path(temp)
        stage = work / "ocr"
        lib = stage / "lib"
        lib.mkdir(parents=True)
        for url, checksum in wheels.items():
            wheel = work / url.rsplit("/", 1)[1]
            print("Preparing", wheel.name, flush=True)
            fetch(url, wheel, checksum)
            with ZipFile(wheel) as archive:
                for item in archive.infolist():
                    parts = Path(item.filename).parts
                    if wheel.name.startswith("pyyaml-") and item.filename.endswith(".pyd"):
                        continue  # Keep temporary setup libraries unloadable on Windows.
                    if (not item.is_dir() and not parts[0].endswith(".data")
                            and not {"tests", "__pycache__"}.intersection(parts)
                            and not item.filename.lower().endswith((".exe", ".pyc"))):
                        archive.extract(item, work / "yaml-lib" if wheel.name.startswith("pyyaml-") else lib)
        sys.path.insert(0, str(work / "yaml-lib"))
        import yaml
        for name, checksum in HASHES.items():
            if name.endswith(".onnx"):
                base = "https://huggingface.co/PaddlePaddle/PP-OCRv6_" + Path(name).stem + "_onnx/resolve/main/inference."
                print("Preparing", name, flush=True)
                fetch(base + "onnx", stage / name, checksum)
                if name == "small_rec.onnx":
                    fetch(base + "yml", work / "rec.yml", "ab078671bb49f06228eadccd34f1bb501e157f7a047095ffb943ba81512c77d1")
        keys = yaml.safe_load((work / "rec.yml").read_text("utf8"))["PostProcess"]["character_dict"]
        (stage / "small.txt").write_bytes("\r\n".join(keys).encode("utf8"))
        verify(stage / "small.txt", HASHES["small.txt"])
        stage.rename(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", type=Path, default=PACK)
    prepare(parser.parse_args().target)
