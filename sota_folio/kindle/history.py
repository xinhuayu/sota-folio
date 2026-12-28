"""Remember verified device filenames independently of local output numbering."""
import hashlib
import json
import os
from pathlib import Path
from uuid import uuid4

from sota_folio.preferences import preferences_file
from . import transfer


def receipt(source, device, suffix):
    identity = [device["id"].casefold(), str(Path(source).resolve()).casefold(), suffix.lower()]
    key = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    return preferences_file().parent / "Kindle transfers" / (key + ".json")


def remember(path, name, digest):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix("." + uuid4().hex + ".tmp")
    try:
        temp.write_text(json.dumps(dict(name=name, digest=digest)), encoding="utf8")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def send_book(report, target, device, planned, override, backup):
    name, numbered = planned
    path = previous = None
    if report.get("source") and device.get("id"):
        path = receipt(report["source"], device, target.suffix)
        try:
            record = json.loads(path.read_text(encoding="utf8"))
        except FileNotFoundError:
            pass
        else:
            name, previous = record["name"], record["digest"]
            if Path(name).name != name or Path(name).suffix.lower() != target.suffix.lower() or not previous:
                raise ValueError("Invalid Kindle transfer record. Check the saved filename.")
    force = override and not numbered
    digest = transfer._hash(target)
    if report.get("saved_sha256", digest) != digest:
        raise ValueError("Saved file changed. Convert again before copying.")
    result = transfer.copy_to_kindle(target, device, name=name, backup_folder=backup,
                                     replace_existing=force or previous is not None,
                                     previous=None if force else previous)
    if path and result.get("kindle_verified"):
        try:
            remember(path, Path(result["kindle_copy"]).name, digest)
        except OSError as error:
            report.setdefault("warnings", []).append(f"Could not remember the Kindle transfer for next time. {error}")
    return result
