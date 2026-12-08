"""Build a local wheel bundle from the project's verified installed environments.

No package index, credentials, model calls, or dataset downloads. Run from the
application Python. Outputs are for this Python ABI/platform, not universal wheels.
"""

import argparse
import base64
import csv
import hashlib
import io
import json
import re
import zipfile
from importlib.metadata import distributions
from pathlib import Path

from packaging.requirements import Requirement
from packaging.tags import parse_tag, sys_tags
from packaging.utils import canonicalize_name


def selection(app, evaluation):
    def discover(path):
        return {
            canonicalize_name(d.metadata["Name"]): d
            for d in distributions(path=[str(path)])
        }

    main, extra = discover(app), discover(evaluation)
    chosen = {**extra, **main}
    # These three evaluation versions satisfy BOTH sets of runtime constraints.
    for name in ["jiter", "rich", "fsspec"]:
        chosen[name] = extra[name]
    for name, dist in chosen.items():
        for raw in dist.requires or []:
            req = Requirement(raw)
            if req.marker and not req.marker.evaluate({"extra": ""}):
                continue
            dependency = chosen.get(canonicalize_name(req.name))
            if dependency is None or not req.specifier.contains(
                dependency.version, prereleases=True
            ):
                raise ValueError(f"unsatisfied_requirement:{name}:{req}")
    return chosen


def make_wheel(dist, target):
    entries = list(dist.files or [])
    metadata = next((p for p in entries if str(p).endswith(".dist-info/WHEEL")), None)
    if metadata is None:
        raise ValueError(
            "installed_distribution_has_no_wheel_record:" + dist.metadata["Name"]
        )
    stem = str(metadata).split("/")[0].removesuffix(".dist-info")
    wheel_metadata = dist.locate_file(metadata).read_text()
    supported = set(sys_tags())
    tag = next(
        (
            t.strip()
            for t in re.findall(r"^Tag: (.+)$", wheel_metadata, re.MULTILINE)
            if parse_tag(t.strip()) & supported
        ),
        None,
    )
    if tag is None:
        raise ValueError("no_compatible_installed_wheel_tag:" + stem)
    filename = f"{stem}-{tag}.whl"
    path = target / filename
    site = Path(dist.locate_file("")).resolve()
    prefix = site.parents[2]
    hashes = []
    with zipfile.ZipFile(
        path, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=1
    ) as archive:
        for entry in entries:
            entry_name = str(entry)
            if (
                entry_name.endswith(
                    ("/RECORD", "/INSTALLER", "/direct_url.json", "/REQUESTED")
                )
                or "__pycache__" in entry.parts
            ):
                continue
            source = Path(dist.locate_file(entry)).resolve()
            if not source.is_file():
                raise ValueError("missing_installed_file:" + str(entry))
            if source.is_relative_to(site):
                name = source.relative_to(site).as_posix()
            elif source.is_relative_to(prefix / "bin"):
                name = (
                    stem
                    + ".data/scripts/"
                    + source.relative_to(prefix / "bin").as_posix()
                )
            elif source.is_relative_to(prefix):
                name = stem + ".data/data/" + source.relative_to(prefix).as_posix()
            else:
                raise ValueError("record_outside_source_environment:" + str(entry))
            payload = source.read_bytes()
            if ".data/scripts/" in name and payload.startswith(b"#!"):
                first, separator, rest = payload.partition(b"\n")
                if b"python" in first:
                    payload = b"#!python" + separator + rest
            info = zipfile.ZipInfo.from_file(source, name)
            info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, payload)
            checksum = (
                base64.urlsafe_b64encode(hashlib.sha256(payload).digest())
                .rstrip(b"=")
                .decode()
            )
            hashes.append((name, "sha256=" + checksum, len(payload)))
        record_name = stem + ".dist-info/RECORD"
        record = io.StringIO()
        writer = csv.writer(record, lineterminator="\n")
        writer.writerows(hashes)
        writer.writerow((record_name, "", ""))
        archive.writestr(record_name, record.getvalue())
    path.chmod(0o600)
    return {
        "name": dist.metadata["Name"],
        "version": dist.version,
        "wheel": filename,
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        "source": str(site),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--app-site",
        type=Path,
        default=Path(".venv-workbench/lib/python3.12/site-packages"),
    )
    parser.add_argument(
        "--evaluation-site",
        type=Path,
        default=Path(".local-tmp/ragas-venv/lib/python3.12/site-packages"),
    )
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    packages = selection(args.app_site, args.evaluation_site)
    args.output.mkdir(parents=True, exist_ok=False, mode=0o700)
    rows = []
    for name, dist in sorted(packages.items()):
        rows.append(make_wheel(dist, args.output))
        print(f"{len(rows)}/{len(packages)} {name} {dist.version}", flush=True)
    (args.output / "requirements.txt").write_text(
        "\n".join(
            f"{row['name']}=={row['version']} --hash=sha256:{row['sha256']}"
            for row in rows
        )
        + "\n"
    )
    (args.output / "manifest.json").write_text(
        json.dumps(
            {
                "origin": "repacked_from_existing_project_environments_not_upstream_wheels",
                "platform": "linux-x86_64-python3.12",
                "packages": rows,
            },
            indent=2,
        )
    )
    for name in ["requirements.txt", "manifest.json"]:
        (args.output / name).chmod(0o600)


if __name__ == "__main__":
    main()
