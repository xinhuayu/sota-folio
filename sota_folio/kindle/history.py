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


def prior_copy(source, device, suffix):
    if not source or not device.get("id"):
        return None
    try:
        record = json.loads(receipt(source, device, suffix).read_text(encoding="utf8"))
    except FileNotFoundError:
        return None
    if isinstance(record, dict):
        name, digest = record.get("name"), record.get("digest")
        if (isinstance(name, str) and Path(name).name == name and ":" not in name
                and Path(name).suffix.lower() == suffix.lower() and isinstance(digest, str) and digest):
            return name, digest
    raise ValueError("Invalid Kindle transfer record. Check the saved filename.")


def plan_batch(sources, stems, device, suffix, limit=240):
    """Allocate all destinations once. Existing receipts take precedence."""
    from sota_folio.filenames import plan_kindle_names, windows_length
    pairs = list(zip(sources, stems, strict=True))
    records = [prior_copy(source, device, suffix) for source, _ in pairs]
    owned = [record[0] for record in records if record]
    if len(owned) != len({n.casefold() for n in owned}):
        raise ValueError("Two saved transfers point to the same Kindle file. Check the books separately.")
    if any(windows_length(n) > limit for n in owned):
        raise ValueError("A saved Kindle filename exceeds the current folder limit.")
    fresh = iter(plan_kindle_names([stem for (_, stem), old in zip(pairs, records) if not old],
                                   suffix, limit, occupied=owned))
    return [(old[0], False, old[1]) if old else (*next(fresh), None) for old in records]


def verify_batch_copy(device, target, name, digest):
    if transfer._hash(target) != digest:
        raise OSError("Local book changed during transfer.")
    if device["kind"] == "folder":
        folder = Path(device["path"])
        if target.suffix.lower() == ".epub":
            folder = folder.parent / "EPUB Books"
        if transfer._hash(folder / name) == digest:
            return
    else:
        result = transfer._shell(dict(action="verify", device=device["id"], source=str(target), name=name))
        if result.get("kindle_verified"):
            return
    raise OSError("Final Kindle check failed. Verify the device copy.")


def send_book(report, target, device, planned, override, backup):
    name, numbered = planned[:2]
    source = report.get("source")
    path = receipt(source, device, target.suffix) if source and device.get("id") else None
    old = prior_copy(source, device, target.suffix)
    if len(planned) == 3:
        expected = (name, planned[2]) if planned[2] else None
        if old != expected:
            raise ValueError("Transfer history changed. Review the Kindle destination and retry.")
    previous = None
    if old:
        name, previous = old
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
