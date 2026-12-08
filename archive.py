"""Local-only, read-only source archive and raw comparison. Python 3.10+."""
import argparse
import hashlib
import json
from pathlib import Path
from datetime import datetime, timezone

def sha(data):
    return hashlib.sha256(data).hexdigest()

def ingest(source, vault):
    source = Path(source)
    if source.suffix.lower() != ".bin":
        raise ValueError("Expected a user-owned .bin file")
    data = source.read_bytes()
    if not data:
        raise ValueError("Empty file")
    digest = sha(data)
    entry = Path(vault) / digest
    entry.mkdir(parents=True, exist_ok=True)
    target = entry / "original.bin"
    try:
        with target.open("xb") as f:
            f.write(data)
    except FileExistsError:
        pass
    if sha(target.read_bytes()) != digest:
        raise ValueError("Archive integrity failure; do not overwrite")
    manifest = entry / "manifest.json"
    record = {"schema": 1, "sha256": digest, "bytes": len(data),
              "ingested_utc": datetime.now(timezone.utc).isoformat(),
              "format_verified": False}
    try:
        with manifest.open("x", encoding="utf-8") as f:
            json.dump(record, f, indent=2)
    except FileExistsError:
        pass
    verify(entry)
    return entry

def verify(entry):
    entry = Path(entry)
    record = json.loads((entry / "manifest.json").read_text(encoding="utf-8"))
    data = (entry / "original.bin").read_bytes()
    if sha(data) != record["sha256"] or len(data) != record["bytes"] or entry.name != record["sha256"]:
        raise ValueError("Archive integrity failure")
    return {"sha256": record["sha256"], "bytes": len(data), "integrity_ok": True}

def raw_diff(a, b):
    a, b = Path(a).read_bytes(), Path(b).read_bytes()
    common = min(len(a), len(b))
    offsets = [i for i in range(common) if a[i] != b[i]]
    return {"sha256_a": sha(a), "sha256_b": sha(b), "size_a": len(a),
            "size_b": len(b), "changed_offsets": offsets,
            "unpaired_bytes": abs(len(a)-len(b)),
            "identical": a == b,
            "warning": "Raw byte differences do not identify training changes; decode verified fields first."}

def main():
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest="command", required=True)
    x = commands.add_parser("ingest")
    x.add_argument("source")
    x.add_argument("--vault", default="vault")
    x = commands.add_parser("verify")
    x.add_argument("entry")
    x = commands.add_parser("diff")
    x.add_argument("a")
    x.add_argument("b")
    args = p.parse_args()
    if args.command == "ingest":
        result = verify(ingest(args.source, args.vault))
    elif args.command == "verify":
        result = verify(args.entry)
    else:
        result = raw_diff(args.a, args.b)
    print(json.dumps(result, indent=2, ensure_ascii=False))

if __name__ == "__main__":
    main()
