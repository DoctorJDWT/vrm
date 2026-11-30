"""Match an installed payload to the qualification kit before collecting measurements."""
import argparse
import hashlib
import json
from pathlib import Path
import sys


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify(root, report):
    manifest = root / "components.json"
    if sha256(manifest) != report["components_sha256"]:
        raise ValueError("The installed component inventory differs from the build in this kit.")
    for relative, expected in json.loads(manifest.read_text(encoding="utf-8"))["files"].items():
        if sha256(root / relative) != expected:
            raise ValueError(f"The installed file differs from the build in this kit: {relative}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("root", type=Path)
    parser.add_argument("--report", type=Path, default=Path(__file__).with_name("build-results.json"))
    args = parser.parse_args()
    try:
        report = json.loads(args.report.read_text(encoding="utf-8"))
        verify(args.root, report)
    except (OSError, ValueError) as error:
        sys.exit(f"VRM qualification stopped. {error}")
    print(f"Installed payload matches installer SHA-256 {report['installer_sha256']}")
