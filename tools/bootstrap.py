"""Fetch the pinned native dependency without changing system tools or TLS policy."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import tarfile
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
VERSION = "1.4"
DIGEST = "14437dbbef3b6dc92483f6507eaf825ab97964a89eecae8cb347a6bec9c32aae"
URL = "https://www.dyncall.org/r1.4/dyncall-1.4.tar.gz"

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--archive", type=Path, help="Use a local archive, still verifying SHA-256.")
    args = parser.parse_args()
    cache = ROOT / ".deps"
    cache.mkdir(exist_ok=True)
    archive = cache / ("dyncall-" + VERSION + ".tar.gz")
    if args.archive:
        if args.archive.resolve() != archive.resolve():
            shutil.copyfile(args.archive, archive)
    elif not archive.exists():
        request = urllib.request.Request(URL, headers={"User-Agent": "NativeEngine-bootstrap/0.1"})
        temporary = archive.with_suffix(".download")
        with urllib.request.urlopen(request, timeout=60) as source, temporary.open("wb") as target:
            shutil.copyfileobj(source, target)
        temporary.replace(archive)
    actual = hashlib.sha256(archive.read_bytes()).hexdigest()
    if actual != DIGEST:
        raise SystemExit("dyncall archive checksum mismatch; refusing to extract")
    destination = cache / ("dyncall-" + VERSION)
    marker = destination / ".nativeengine-source.json"
    if not marker.exists():
        with tarfile.open(archive) as source:
            for entry in source.getmembers():
                target = (cache / entry.name).resolve()
                if not target.is_relative_to(cache.resolve()):
                    raise SystemExit("unsafe archive path")
                source.extract(entry, cache, filter="data")
        marker.write_text(json.dumps({"url": URL, "sha256": actual}), encoding="utf-8")
    license_dir = ROOT / "native-engine" / "third_party"
    license_dir.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(destination / "LICENSE", license_dir / "dyncall-LICENSE.txt")
    print(json.dumps({"dyncall": VERSION, "sha256": actual, "source": str(destination)}))

if __name__ == "__main__":
    main()

