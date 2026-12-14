"""Download the external programs subtitle sync needs (ffmpeg, ffprobe, alass)
into a bin/ folder, verifying pinned SHA-256 checksums.

    python packaging/fetch_tools.py <dest>     # e.g. dist/subhunter-engine/_internal

Layout written under <dest>: bin/ffmpeg, bin/ffprobe, bin/alass-cli (+ .exe
on Windows) and, for shared FFmpeg builds, their libraries (bin/ on Windows,
lib/ on Linux, found through the binaries' $ORIGIN/../lib rpath). License
texts go to licenses/. All three are GPL and run as separate programs.

macOS has no prebuilt alass: build it first (cargo install alass-cli
--version 2.0.0 --locked) and pass its path with ALASS_BINARY.
"""
import hashlib
import io
import os
import platform
import re
import shutil
import stat
import sys
import tarfile
import urllib.request
import zipfile

SONAME = re.compile(r"lib[\w+-]+\.so\.\d+")

BTBN = "https://github.com/BtbN/FFmpeg-Builds/releases/download/autobuild-2026-12-14-12-45/"
RIEDL = "https://ffmpeg.martin-riedl.de/download/macos/arm64/1795207104_9.1/"
ALASS = "https://github.com/kaegi/alass/releases/download/v2.0.0/"

TOOLS = {
    "linux-x86_64": {
        "ffmpeg": (BTBN + "ffmpeg-n9.1-34-g0cad0744d7-linux64-gpl-shared-9.1.tar.xz",
                   "3e6fed090efb1e49b38884c9afc2035d337064f42ced61364621029ebf2c27a5"),
        "alass": (ALASS + "alass-linux64", "7bd0b9ae7e035d3ba940eacffb21243614df36231d47f21f0b4ce42001ab7fcd"),
    },
    "windows-x86_64": {
        "ffmpeg": (BTBN + "ffmpeg-n9.1-34-g0cad0744d7-win64-gpl-shared-9.1.zip",
                   "12ac39d52b937d44f97022ea9e2889bb61dc7c88f826eef4b86557de7ec42f6a"),
        "alass": (ALASS + "alass-windows64.zip", "e81a72f97f592910e909a2352d6b8c0de0801c51ac1383bad4ebf3f2ecdd2fd8"),
    },
    "macos-arm64": {
        "ffmpeg-zip": (RIEDL + "ffmpeg.zip", "1f66e9a690a7f1c9e60b012379f8869c11818d1797f45b21dbb2f2564ba61ae1"),
        "ffprobe-zip": (RIEDL + "ffprobe.zip", "6ef2df5f575042923a28537ab37adf936f28bf3e7b85de23a1447ed447ec1dbd"),
    },
}


def platform_key():
    machine = platform.machine().lower()
    arch = "arm64" if machine in ("arm64", "aarch64") else "x86_64"
    system = {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux")
    return f"{system}-{arch}"


def fetch(url, sha256):
    print(f"downloading {url}", flush=True)
    # Some hosts refuse Python's default User-Agent.
    request = urllib.request.Request(url, headers={"User-Agent": "subhunter-engine-build/1.0"})
    with urllib.request.urlopen(request, timeout=300) as r:
        data = r.read()
    digest = hashlib.sha256(data).hexdigest()
    if digest != sha256:
        sys.exit(f"checksum mismatch for {url}: {digest} != {sha256}")
    return data


def write(path, data, executable=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(data)
    if executable:
        os.chmod(path, os.stat(path).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)


def ffmpeg_shared(data, dest, windows):
    """BtbN shared build: keep ffmpeg/ffprobe, their libraries and the license."""
    wanted_bins = ("ffmpeg.exe", "ffprobe.exe") if windows else ("ffmpeg", "ffprobe")
    if windows:
        archive = zipfile.ZipFile(io.BytesIO(data))
        members = [(n, lambda n=n: archive.read(n)) for n in archive.namelist() if not n.endswith("/")]
    else:
        archive = tarfile.open(fileobj=io.BytesIO(data), mode="r:xz")
        # extractfile() follows symlinks inside the archive.
        members = [(m.name, lambda m=m: archive.extractfile(m).read()) for m in archive.getmembers()
                   if m.isfile() or m.issym()]
    for name, read in members:
        parts = name.split("/")
        base = parts[-1]
        folder = parts[-2] if len(parts) > 1 else ""
        if folder == "bin" and (base in wanted_bins or (windows and base.endswith(".dll"))):
            write(os.path.join(dest, "bin", base), read(), executable=True)
        elif not windows and folder == "lib" and SONAME.fullmatch(base):
            # Only the names the binaries load (libavcodec.so.62), as real
            # files: zip archives cannot keep symlinks, so the .so and
            # .so.62.x.y aliases would be stored as full copies.
            write(os.path.join(dest, "lib", base), read())
        elif base == "LICENSE.txt" and len(parts) == 2:
            write(os.path.join(dest, "licenses", "FFmpeg-LICENSE.txt"), read())


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    dest = os.path.abspath(sys.argv[1])
    key = platform_key()
    if key not in TOOLS:
        sys.exit(f"no tools pinned for {key}")
    tools = TOOLS[key]
    bin_dir = os.path.join(dest, "bin")
    exe = ".exe" if key.startswith("windows") else ""

    if "ffmpeg" in tools:
        ffmpeg_shared(fetch(*tools["ffmpeg"]), dest, windows=bool(exe))
    else:
        for tool in ("ffmpeg", "ffprobe"):
            archive = zipfile.ZipFile(io.BytesIO(fetch(*tools[f"{tool}-zip"])))
            write(os.path.join(bin_dir, tool), archive.read(tool), executable=True)
        write(os.path.join(dest, "licenses", "FFmpeg-LICENSE.txt"),
              b"FFmpeg static build from https://ffmpeg.martin-riedl.de/ (GPL-3.0-or-later).\n"
              b"Source: https://ffmpeg.org/download.html\n")

    if "alass" in tools:
        data = fetch(*tools["alass"])
        if tools["alass"][0].endswith(".zip"):
            archive = zipfile.ZipFile(io.BytesIO(data))
            name = next(n for n in archive.namelist() if n.endswith("alass-cli.exe"))
            write(os.path.join(bin_dir, "alass-cli.exe"), archive.read(name), executable=True)
        else:
            write(os.path.join(bin_dir, "alass-cli"), data, executable=True)
    else:
        built = os.environ.get("ALASS_BINARY")
        if not built:
            sys.exit("set ALASS_BINARY to a built alass-cli on this platform")
        os.makedirs(bin_dir, exist_ok=True)
        shutil.copy2(built, os.path.join(bin_dir, "alass-cli" + exe))
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    shutil.copy2(os.path.join(repo, "bin", "LICENSE.alass.txt"), os.path.join(dest, "licenses", "alass-LICENSE.txt"))
    print("tools in", bin_dir, ":", ", ".join(sorted(os.listdir(bin_dir))))


if __name__ == "__main__":
    main()
