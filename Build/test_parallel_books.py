"""Exercise parallel scheduling, isolated conversion, and filename collisions."""
import threading
from pathlib import Path
from tempfile import TemporaryDirectory
from sota_folio.jobs import Job, isolated_conversion, next_book
from sota_folio.books import Book
from sota_folio.cancellation import checkpoint
from sota_folio.filenames import available_output
from sota_folio.preferences import Preferences, load, save


def results(job):
    events = []
    while True:
        event = job.events.get(timeout=120)
        if event[0] == "finished":
            return events
        events.append(event)


def check_stop(cancel):
    gate = threading.Barrier(3, timeout=15)
    def process(item):
        gate.wait()
        gate.wait()
        checkpoint()
        return item

    job = Job(range(6), process, 2)
    job.start()
    gate.wait()
    (job.cancel if cancel else job.stop).set()
    gate.wait()
    events = results(job)
    assert [item for state, item, _ in events if state == "not run"] == [2, 3, 4, 5]
    assert sum(state == ("cancelled" if cancel else "saved") for state, _, _ in events) == 2


def check_auto():
    for names, peak in (("pppttt", "pptt"), ("tttp", "pttt"), ("ppp", "pp"), ("ttttt", "tttt")):
        waiting = [Book(Path(f"{i}.pdf" if letter=="p" else f"{i}.epub"))
                   for i,letter in enumerate(names)]
        active = []
        while waiting:
            idx = next_book(waiting, active, True, 4)
            if idx is None:
                break
            active.append(waiting.pop(idx))
        assert "".join("p" if b.is_pdf else "t" for b in active) == peak


def check_mixed_refill():
    books = [Book(Path(f"{i}.pdf" if i < 3 else f"{i}.epub")) for i in range(7)]
    release = threading.Event()
    started = threading.Barrier(3, timeout=15)

    def process(book):
        if book in books[:2]:
            started.wait()
            assert release.wait(20)
        return book.path.name

    job = Job(books, process, workers=0)
    job.start()
    completed = []
    try:
        started.wait()
        while len(completed) < 4:
            event, book, _ = job.events.get(timeout=10)
            assert book != books[2], "Third PDF started before a PDF slot opened"
            if event == "saved":
                completed.append(book)
        assert set(completed) == set(books[3:])
    finally:
        release.set()
    assert {book for event, book, _ in results(job) if event == "saved"} == set(books[:3])


def check_conversions(folder):
    saved = folder / "sample.epub"
    saved.write_bytes(b"keep")
    targets = []
    for index in range(4):
        targets.append(available_output(folder, "sample", ".epub", reserved=targets))
        (folder / f"{index}.txt").write_text(f"Test chapter {index}\n\nThis is a paragraph.", encoding="utf8")

    stages = {i: [] for i in range(4)}
    def process(i):
        source = folder / ("missing.txt" if i == 1 else f"{i}.txt")
        return isolated_conversion(source, targets[i], {}, False, job.workers, job.cancel, stages[i].append)

    job = Job(range(4), process, 3)
    job.start()
    events = results(job)
    assert all(event == "started" for event, _, _ in events[:3]), events
    assert sorted(i for state, i, _ in events if state == "saved") == [0, 2, 3], events
    assert [i for state, i, _ in events if state == "failed"] == [1]
    for i in (0,2,3):
        assert stages[i][0] == "Checking source" and stages[i][-1] == "Writing EPUB"
    assert saved.read_bytes() == b"keep" and len(set(targets)) == 4
    assert all(p.exists() == (i != 1) for i,p in enumerate(targets))


if __name__ == "__main__":
    check_auto()
    check_mixed_refill()
    for cancel in (True, False):
        check_stop(cancel)
    with TemporaryDirectory() as tmp:
        folder = Path(tmp)
        path = folder / "settings.json"
        for count in (0, 1, 2, 3, 99):
            assert save(Preferences(parallel_books=count), path)
            assert load(path).parallel_books == (count if count <= 3 else 0)
        check_conversions(folder)
    print("Parallel conversions, stop, cancellation, failure isolation and output names passed.")
