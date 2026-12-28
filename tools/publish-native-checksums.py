"""Release only allowlisted compiled assets; never publish a checkout or CI logs."""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import zipfile

REPO = "Luncor/NovelForge-Updates"
STABLE = "native-checksum-stable"
MANIFEST = "native-latest.checksums.json"
BOOTSTRAP = "NovelForge.Launcher.exe"
SHA = re.compile(r"[0-9a-f]{40}")
VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")


def require(condition, message):
    if not condition:
        raise ValueError(message)


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "Duplicate JSON field")
        result[key] = value
    return result


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_object)


def version_tuple(value):
    require(isinstance(value, str) and VERSION.fullmatch(value), "Invalid version")
    parts = tuple(map(int, value.split(".")))
    require(all(part <= 2147483647 for part in parts), "Version component out of range")
    return parts


def request(path):
    data = read_json(path)
    require(set(data) == {"version", "sourceCommit", "validationRun", "approval", "previousVersion"}, "Unexpected request format")
    version_tuple(data["version"])
    require(isinstance(data["sourceCommit"], str) and SHA.fullmatch(data["sourceCommit"]), "Invalid source revision")
    require(type(data["validationRun"]) is int and data["validationRun"] > 0, "Invalid validation run")
    if data["approval"] == "first-physical-test":
        require(data["previousVersion"] is None, "First release cannot replace a live channel")
    elif data["approval"] == "repair-physical-test":
        require(data["previousVersion"] == "0.1.0" and data["version"] in ("0.1.1", "0.1.2"), "Repair test must retain the original stable channel")
    elif data["approval"] == "accepted-update":
        require(version_tuple(data["version"]) > version_tuple(data["previousVersion"]), "Update must be newer")
    else:
        raise ValueError("No explicit release approval")
    return data


def gh(*args):
    result = subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if result.returncode:
        raise RuntimeError("GitHub command failed; no private output emitted")
    return result.stdout


def api(endpoint):
    return json.loads(gh("api", "repos/" + REPO + "/" + endpoint))


def verify_validation(req):
    run = api("actions/runs/" + str(req["validationRun"]))
    require(run["conclusion"] == "success" and run["status"] == "completed"
            and run["path"] == ".github/workflows/windows-validation.yml"
            and run["head_branch"] == "main" and run["event"] == "push", "Validation did not pass")
    source_request = api("contents/ci/source-sha.txt?ref=" + run["head_sha"])
    actual = base64.b64decode(source_request["content"]).decode("utf-8").strip()
    require(actual == req["sourceCommit"], "Release and validated source differ")


def hash_file(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest().upper()


def verify_manifest(data, version):
    require(set(data) == {"schema", "product", "channel", "runtime", "version", "sourceCommit", "sha256", "bytes"}, "Invalid checksum schema")
    require(type(data["schema"]) is int and data["schema"] == 1 and data["product"] == "NovelForge"
            and data["channel"] == "stable" and data["runtime"] == "win-x64" and data["version"] == version, "Invalid release identity")
    require(isinstance(data["sourceCommit"], str) and SHA.fullmatch(data["sourceCommit"]), "Invalid source SHA")
    require(isinstance(data["sha256"], str) and re.fullmatch(r"[0-9A-F]{64}", data["sha256"]), "Invalid checksum")
    require(type(data["bytes"]) is int and 0 < data["bytes"] <= 1024 ** 3, "Invalid package size")


def verify_delivery(folder, req):
    version = req["version"]
    files = [folder / ("NovelForge-" + version + "-win-x64.zip"), folder / BOOTSTRAP, folder / MANIFEST]
    require(set(p.name for p in folder.iterdir()) == {p.name for p in files}, "Delivery contains unexpected files")
    require(all(p.is_file() and not p.is_symlink() for p in files), "Missing release file")
    data = read_json(files[2])
    verify_manifest(data, version)
    require(data["sourceCommit"] == req["sourceCommit"], "Package source differs")
    require(files[0].stat().st_size == data["bytes"] and hash_file(files[0]) == data["sha256"], "ZIP digest differs")
    with files[1].open("rb") as stream:
        require(stream.read(2) == b"MZ", "Invalid Windows bootstrap")
    with zipfile.ZipFile(files[0]) as archive:
        names = set()
        forbidden = {".pdb", ".cs", ".csproj", ".log", ".part", ".html", ".slnx", ".git"}
        for entry in archive.infolist():
            name = entry.filename.replace("\\", "/")
            parts = name.rstrip("/").split("/")
            require(not name.startswith("/") and all(p and p not in (".", "..") and ":" not in p for p in parts), "Invalid ZIP path")
            require(name.casefold() not in names, "Duplicate ZIP path")
            names.add(name.casefold())
            require(Path(name).suffix.lower() not in forbidden and not any(p.lower() in {".git", "previewdata", "projects", "backups"} for p in parts), "Unexpected private file")
            require(parts[-1].lower() not in {"settings.json", BOOTSTRAP.lower()}, "Unexpected profile or bootstrap")
        require({"novelforge.exe", "novelforge.installer-readiness-v1", "licenses/forgericheditor-license",
                 "licenses/forgericheditor-third-party-notices.md"} <= names, "Required application or legal notice missing")
        if version_tuple(version) >= (0, 1, 10):
            name = "Tools/NovelForge.UpdateHost.exe"
            require(name.casefold() in names, "Verified automatic maintenance host missing")
            host = archive.getinfo(name)
            require(0 < host.file_size <= 512 * 1024 ** 2, "Automatic maintenance host length invalid")
            with archive.open(host) as stream:
                require(stream.read(2) == b"MZ", "Invalid Windows automatic maintenance host")
    return files


def releases():
    # Include drafts and prereleases; an existing version must never be replaced.
    result = {}
    for page in range(1, 101):
        rows = api("releases?per_page=100&page=" + str(page))
        result.update({r["tag_name"]: r for r in rows})
        if len(rows) < 100:
            return result
    raise ValueError("Too many releases to verify safely")


def download(tag, name, folder):
    gh("release", "download", tag, "--repo", REPO, "--pattern", name, "--dir", str(folder))
    return folder / name


def verify_previous(req, folder):
    existing = releases()
    tag = "native-v" + req["version"]
    require(tag not in existing, "Version already exists; never overwrite")
    prior = req["previousVersion"]
    if prior is None:
        require(STABLE not in existing and not any(t.startswith("native-v") for t in existing), "First release requires an empty native channel")
        return
    previous_tag = "native-v" + prior
    require(STABLE in existing and previous_tag in existing, "Previous release missing")
    require(not existing[STABLE]["draft"] and not existing[previous_tag]["draft"], "Previous release is not public")
    version_folder, stable_folder = folder / "version", folder / "stable"
    version_folder.mkdir()
    stable_folder.mkdir()
    immutable = download(previous_tag, MANIFEST, version_folder)
    alias = download(STABLE, MANIFEST, stable_folder)
    require(immutable.read_bytes() == alias.read_bytes(), "Stable alias differs from immutable release")
    verify_manifest(read_json(immutable), prior)
    bootstrap = download(previous_tag, BOOTSTRAP, version_folder)
    if req["approval"] == "accepted-update" and prior == "0.1.0" and req["version"] == "0.1.3":
        # Keep validating the live 0.1.0 manifest for rollback, but reuse the
        # immutable bootstrap physically installed and accepted with 0.1.2.
        tested_tag = "native-v0.1.2"
        require(tested_tag in existing and not existing[tested_tag]["draft"], "Accepted bootstrap release is not public")
        tested_folder = folder / "accepted-bootstrap"
        tested_folder.mkdir()
        bootstrap = download(tested_tag, BOOTSTRAP, tested_folder)
        require(hash_file(bootstrap) == "180C9953B7F4CDD5A8701B090C91CAA3F00D0F4508684D9D5FEE4E5317E74CB7", "Accepted bootstrap hash differs")
    if req["approval"] == "repair-physical-test":
        require(hash_file(bootstrap) == "A9E662BF7427453C03BC9424FF91AFBC7DA66B25E14B95BDF5E4AD1A1B187CB1", "Unexpected old bootstrap")
    (folder / BOOTSTRAP).write_bytes(bootstrap.read_bytes())


def remote_verify(tag, files):
    rows = json.loads(gh("release", "view", tag, "--repo", REPO, "--json", "assets"))["assets"]
    assets = {asset["name"]: asset for asset in rows}
    require(set(assets) == {p.name for p in files}, "Unexpected remote assets")
    with tempfile.TemporaryDirectory() as td:
        for path in files:
            asset = assets[path.name]
            require(asset["size"] == path.stat().st_size, "Remote asset length differs")
            # gh release view may not expose digest on older CLI builds. Download
            # and hash the exact remote bytes if no server-side digest is available.
            digest = asset.get("digest")
            if digest:
                require(digest.lower() == "sha256:" + hash_file(path).lower(), "Remote digest differs")
            else:
                remote = download(tag, path.name, Path(td))
                require(hash_file(remote) == hash_file(path), "Remote bytes differ")


def publish(folder, req):
    files = verify_delivery(folder, req)
    with tempfile.TemporaryDirectory() as td:
        verify_previous(req, Path(td))
        if req["previousVersion"] is not None and req["approval"] != "repair-physical-test":
            require(hash_file(Path(td) / BOOTSTRAP) == hash_file(files[1]), "Updater bootstrap changed")
        tag = "native-v" + req["version"]
        require(SHA.fullmatch(os.environ.get("GITHUB_SHA", "")), "Missing public workflow commit")
        title = "Novel Forge " + req["version"]
        notes = ("First Windows test release; physical acceptance pending." if req["approval"] == "first-physical-test"
                 else "Owner-approved Windows update.")
        if req["approval"] == "repair-physical-test":
            notes = "Installer repair test; stable update channel unchanged; physical acceptance pending."
        flags = ["--prerelease"] if req["approval"] in ("first-physical-test", "repair-physical-test") else []
        gh("release", "create", tag, *(str(p) for p in files), "--repo", REPO, "--target", os.environ["GITHUB_SHA"],
           "--draft", "--latest=false", "--title", title, "--notes", notes, *flags)
        remote_verify(tag, files)
        gh("release", "edit", tag, "--repo", REPO, "--draft=false", "--latest=false")
        if req["approval"] == "repair-physical-test":
            print("NF_REPAIR_TEST_PUBLISHED " + req["version"])
            return
        # Only after the version and all assets are public, move the stable alias.
        if req["previousVersion"] is None:
            gh("release", "create", STABLE, str(files[2]), "--repo", REPO, "--target", os.environ["GITHUB_SHA"],
               "--draft", "--prerelease", "--latest=false", "--title", "Novel Forge update channel",
               "--notes", "Checksum metadata for the installed updater. Download the versioned installer instead.")
            remote_verify(STABLE, [files[2]])
            gh("release", "edit", STABLE, "--repo", REPO, "--draft=false", "--latest=false")
        else:
            try:
                gh("release", "upload", STABLE, str(files[2]), "--repo", REPO, "--clobber")
                remote_verify(STABLE, [files[2]])
            except (RuntimeError, ValueError):
                old = Path(td) / "stable" / MANIFEST
                gh("release", "upload", STABLE, str(old), "--repo", REPO, "--clobber")
                remote_verify(STABLE, [old])
                raise
        # Only the fully verified normal release becomes GitHub Latest, after the stable alias moves.
        if not flags:
            gh("release", "edit", tag, "--repo", REPO, "--latest")
            require(api("releases/latest")["tag_name"] == tag, "Latest version marker differs")
        print("NF_RELEASE_PUBLISHED " + req["version"])


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("mode", choices=["prepare", "publish"])
    parser.add_argument("request", type=Path)
    parser.add_argument("folder", type=Path)
    args = parser.parse_args()
    require(os.environ.get("GITHUB_REPOSITORY") == REPO and os.environ.get("GITHUB_REF") == "refs/heads/main"
            and os.environ.get("GITHUB_ACTOR") == "Luncor", "Owner main workflow only")
    req = request(args.request)
    verify_validation(req)
    if args.mode == "prepare":
        args.folder.mkdir()
        verify_previous(req, args.folder)
        print("NF_RELEASE_GATE_OK")
    else:
        publish(args.folder, req)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError, OSError, KeyError, TypeError, zipfile.BadZipFile) as error:
        print("NF_RELEASE_FAILED: " + (str(error) if type(error) in (ValueError, RuntimeError) and not isinstance(error, json.JSONDecodeError) else type(error).__name__), file=sys.stderr)
        sys.exit(1)
