"""Prepare the offline Windows x64 OCR pack. Only the build step uses the network."""
import argparse
from hashlib import file_digest
import json
from pathlib import Path
import shutil
import subprocess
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


def prepare_cleanup(target):
    """Pinned pikepdf and lxml wheels. NumPy and packaging come from the OCR pack."""
    wheels = json.loads(Path(__file__).with_name("cleanup-wheels.json").read_text("utf8"))
    if target.exists():
        if not all((target / name / "__init__.py").exists() for name in ("pikepdf", "lxml")) or not (target / "wheels.json").is_file() or json.loads((target / "wheels.json").read_text("utf8")) != wheels:
            raise ValueError("Incomplete or outdated PDF cleanup runtime. Move runtime/cleanup aside before rebuilding.")
        return
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        stage = Path(temp) / "cleanup"
        for url, checksum in wheels.items():
            wheel = Path(temp) / url.rsplit("/", 1)[1]
            fetch(url, wheel, checksum)
            with ZipFile(wheel) as archive:
                for entry in archive.infolist():
                    if not entry.is_dir() and "tests" not in Path(entry.filename).parts:
                        archive.extract(entry, stage)
        (stage / "wheels.json").write_text(json.dumps(wheels, indent=2), "utf8")
        stage.rename(target)


def prepare_turbojpeg(target):
    """Provision the same JPEG transform library used by portable builds."""
    dll_hash = "05e192eba3d8dd9be0db5b262718dd166454adad64d1de2f282c13671b2f600f"
    if target.exists():
        verify(target / "turbojpeg.dll", dll_hash)
        return
    package = "libjpeg-turbo-3.2.1-hfd05255_0"
    url = f"https://conda.anaconda.org/conda-forge/win-64/{package}.conda"
    checksum = "195be7b2ff1eeff02b31cf366437a38d84560c2f6c4facd56b2969024f50957f"
    with tempfile.TemporaryDirectory(dir=target.parent) as temp:
        work = Path(temp)
        fetch(url, work / "jpeg.zip", checksum)
        with ZipFile(work / "jpeg.zip") as archive:
            tar = archive.extract(f"pkg-{package}.tar.zst", work)
        paths = ["Library/bin/turbojpeg.dll", "Library/share/doc/libjpeg-turbo/LICENSE.md",
                 "Library/share/doc/libjpeg-turbo/README.ijg"]
        unpack = subprocess.run(["tar.exe", "-xf", tar, *paths], cwd=work, capture_output=True)
        if unpack.returncode:
            # Older Windows tar versions lack zstd support.
            subprocess.run(["7z.exe", "x", "-y", tar], cwd=work, check=True)
            subprocess.run(["tar.exe", "-xf", Path(tar).with_suffix(""), *paths], cwd=work, check=True)
        stage = work / "turbojpeg"
        stage.mkdir()
        for path in paths:
            shutil.copyfile(work / path, stage / Path(path).name)
        verify(stage / "turbojpeg.dll", dll_hash)
        (stage / "SOURCE.txt").write_text(f"{url}\nSHA-256 {checksum}\n", encoding="utf8")
        stage.rename(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--target", type=Path, default=PACK)
    target = parser.parse_args().target
    prepare(target)
    prepare_cleanup(target.parent / "cleanup")
    prepare_turbojpeg(target.parent / "turbojpeg")
