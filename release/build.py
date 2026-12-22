"""Build the signed Windows x64 installer. Invoked by Build-Release.ps1."""
import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
RELEASE = ROOT / "release"
CACHE = ROOT / "bin/release-cache"
VERSION = "0.1.2"
MODEL = "face_detection_yunet_2023mar.onnx"
MODEL_REV = "48b10fa505aeb51fbd127fc60a5c660040e823b7"
HAND_MODELS = {
    "palm_detection_mediapipe_2023feb.onnx": "78ff51c38496b7fc8b8ebdb6cc8c1abb02fa6c38427c6848254cdaba57fcce7c",
    "handpose_estimation_mediapipe_2023feb.onnx": "db0898ae717b76b075d9bf563af315b29562e11f8df5027a1ef07b02bef6d81c",
}
DRIVER = "https://github.com/VirtualDrivers/Virtual-Display-Driver/releases/download/25.7.23/"
PYTHON = "https://github.com/astral-sh/python-build-standalone/releases/download/20261124/"
ASSETS = {
    "python.tar.gz": (PYTHON + "cpython-3.12.16%2B20261124-x86_64-pc-windows-msvc-install_only.tar.gz",
                      "8152ff5b6c6c044ddbbaa3531dda59cb9ce5bd6cb670d4c9ac2e3ab91afa8778"),
    "driver.zip": (DRIVER + "VirtualDisplayDriver-x86.Driver.Only.zip",
                   "e24210692b442b39af763536330ce78b423f19342b7a7792c26de3944e418b3a"),
    MODEL: (f"https://media.githubusercontent.com/media/opencv/opencv_zoo/{MODEL_REV}/models/face_detection_yunet/{MODEL}",
            "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4"),
    "vc_redist.x64.exe": ("https://download.visualstudio.microsoft.com/download/pr/e9604e21-4b79-4096-a4b3-1b63d4b55b4d/"
                          "CC0FF0EB1DC3F5188AE6300FAEF32BF5BEEBA4BDD6E8E445A9184072096B713B/VC_redist.x64.exe",
                          "cc0ff0eb1dc3f5188ae6300faef32bf5beeba4bdd6e8e445a9184072096b713b"),
    "inno.exe": ("https://github.com/jrsoftware/issrc/releases/download/is-6_5_4/innosetup-6.5.4.exe",
                 "fa73bf47a4da250d185d07561c2bfda387e5e20db77e4570004cf6a133cc10b1"),
}
for name, checksum in HAND_MODELS.items():
    directory = name.split("_2023feb")[0]
    ASSETS[name] = (f"https://media.githubusercontent.com/media/opencv/opencv_zoo/{MODEL_REV}/models/{directory}/{name}", checksum)


def run(*args, **kwargs):
    subprocess.run(args, check=True, cwd=ROOT, **kwargs)


def digest(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def fetch(name):
    url, expected = ASSETS[name]
    target = CACHE / name
    if not target.exists() or digest(target) != expected:
        temp = target.with_suffix(".download")
        run("curl.exe", "--fail", "--location", "--retry", "3", "--silent", "--show-error", "-o", temp, url)
        if digest(temp) != expected:
            raise RuntimeError(f"Checksum mismatch for {name}")
        temp.replace(target)
    return target


def build(args, payload, out):
    checks = {}

    def check(name, *command, **kwargs):
        result = subprocess.run(command, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, errors="replace", **kwargs)
        print(result.stdout, flush=True)
        result.check_returncode()
        checks[name] = {"exit_code": result.returncode, "output": result.stdout.strip()}

    for name in ASSETS:
        fetch(name)
    compiler = CACHE / "compiler/ISCC.exe"
    if not compiler.exists():
        run(CACHE / "inno.exe", "/CURRENTUSER", "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART",
            "/NOICONS", f"/DIR={compiler.parent}")
    run("tar", "-xf", CACHE / "python.tar.gz", "-C", payload)
    python = payload / "python/python.exe"
    wheels = CACHE / "wheels"
    wheels.mkdir(exist_ok=True)
    pip = [python, "-IsB", "-m", "pip", "--isolated", "--disable-pip-version-check"]
    hashes = ["--require-hashes", "--only-binary=:all:", "-r", RELEASE / "requirements.lock"]
    run(*pip, "download", "--dest", wheels, *hashes)
    run(*pip, "install", "--no-index", "--no-compile", "--find-links", wheels, *hashes)
    run(*pip, "check")
    binary = payload / "bin"
    run("dotnet", "restore", "Vrm.csproj", "-r", "win-x64", "--locked-mode")
    run("dotnet", "publish", "Vrm.csproj", "-c", "Release", "-r", "win-x64", "--self-contained",
        "true", "--no-restore", "-o", binary, "-p:DebugType=None", "-p:DebugSymbols=false", f"-p:Version={VERSION}")
    helper = binary / "VrmPersistentAdapters.exe"
    run("uv", "run", "--isolated", "--with", "ziglang==0.15.2", "python", "-m", "ziglang", "cc",
        ROOT / "prototypes/adapter/PersistentAdapters.c", "-target", "x86_64-windows-gnu", "-mcpu=baseline",
        "-O2", "-s", "-lsetupapi", "-lcfgmgr32", "-o", helper)
    driver = binary / "driver"
    driver.mkdir()
    with zipfile.ZipFile(CACHE / "driver.zip") as archive:
        for name in ("MttVDD.inf", "MttVDD.dll", "mttvdd.cat"):
            (driver / name).write_bytes(archive.read(f"VirtualDisplayDriver/{name}"))
    # Verify the Windows catalog and its membership, including the INF actually staged.
    run(args.signtool, "verify", "/pa", "/c", driver / "mttvdd.cat", driver / "MttVDD.dll")
    run(args.signtool, "verify", "/pa", "/c", driver / "mttvdd.cat", driver / "MttVDD.inf")
    run(args.signtool, "verify", "/pa", CACHE / "vc_redist.x64.exe")
    source = payload / "prototypes/webcam"
    source.mkdir(parents=True)
    for name in ("workspace", "desktop_session", "startup_screen", "windows_startup", "recovery", "preview", "monitor_settings",
                 "layout_preview", "glass_panel", "workspace_styles", "settings_pages", "camera_presence", "camera_capture",
                 "window_zones", "hand_gestures", "monitor_gizmo", "physical_display"):
        shutil.copy2(ROOT / f"prototypes/webcam/{name}.py", source)
    (binary / "webcam").mkdir()
    shutil.copy2(CACHE / MODEL, binary / "webcam")
    for name in HAND_MODELS:
        shutil.copy2(CACHE / name, binary / "webcam")
    (payload / "assets").mkdir()
    shutil.copy2(ROOT / "assets/vrm-workspace.ico", payload / "assets")
    notices = payload / "notices"
    shutil.copytree(RELEASE / "notices", notices)
    shutil.copy2(compiler.parent / "license.txt", notices / "InnoSetup.txt")
    shutil.copy2(RELEASE / "requirements.lock", notices)
    packages = json.loads((ROOT / "obj/project.assets.json").read_text(encoding="utf-8-sig"))["packageFolders"]
    libraries = json.loads((binary / "Vrm.deps.json").read_text())["libraries"]
    for package in libraries:
        name, version = package.removeprefix("runtimepack.").split("/")
        for root in packages:
            folder = Path(root) / name.lower() / version
            if folder.is_dir():
                for document in folder.iterdir():
                    if document.name.upper().startswith(("LICENSE", "THIRD-PARTY-NOTICES")) or document.suffix == ".nuspec":
                        shutil.copy2(document, notices / f"{name}-{document.name}")
                break
    # Smoke-test the exact payload with an isolated interpreter and no global .NET installation.
    check("packaged_runtime", python, "-IsB", RELEASE / "smoke.py", payload)
    check("packaged_camera_absent", python, "-IsB", RELEASE / "check_pose_stream.py", payload)
    for suite in ("prototypes/webcam", "benchmarks/desktop", "release"):
        check(suite, python, "-IsB", "-m", "unittest", "discover", "-s", ROOT / suite)
    check("pacing", "dotnet", "run", "--project", "benchmarks/pacing/PacingChecks.csproj", "-c", "Release")
    check("gestures", "dotnet", "run", "--project", "benchmarks/gestures/GestureChecks.csproj", "-c", "Release")
    check("projection_recovery", "dotnet", "run", "--project", "benchmarks/capture/CaptureChecks.csproj",
          "-c", "Release", "--", "--recovery-only")
    camera_env = {**os.environ, "VRM_TEST_RUNTIME_ROOT": str(payload)}
    check("packaged_camera_stills", python, "-IsB", ROOT / "benchmarks/camera/verify_models.py", env=camera_env)
    check("packaged_camera_motion", python, "-IsB", ROOT / "benchmarks/camera/verify_temporal.py",
          "--cache", CACHE / "camera-fixtures", env=camera_env)
    check("native_adapter_scenarios", "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
          "-File", ROOT / "prototypes/adapter/Test-PersistentAdapters.ps1")
    check("packaged_display_enumeration", binary / "Vrm.exe", "--list",
          env={**os.environ, "DOTNET_ROOT": str(payload / "no-global-dotnet")})
    signer = [args.signtool, "sign", "/sha1", args.thumbprint, "/fd", "sha256"]
    if not args.test:
        signer.extend(["/tr", "http://timestamp.digicert.com", "/td", "sha256"])
    for file in (helper, binary / "Vrm.exe"):
        run(*signer, file)
    inventory = {"version": VERSION, "platform": "Windows 11 x64 build 26100 or later",
                 "dotnet": list(libraries), "inputs": ASSETS,
                 "python_wheels": (RELEASE / "requirements.lock").read_text().splitlines(),
                 "files": {f.relative_to(payload).as_posix(): digest(f) for f in sorted(payload.rglob("*")) if f.is_file()}}
    (payload / "components.json").write_text(json.dumps(inventory, indent=2), encoding="utf-8")
    name = f"VRM-Workspace-{VERSION}-win-x64" + ("-TEST" if args.test else "")
    # ISCC expands $q and $f after parsing /S. Literal nested quotes in /S
    # cause it to split the SDK's "Program Files (x86)" path into arguments.
    sign_command = f"$q{args.signtool}$q " + subprocess.list2cmdline(signer[1:]) + " $f"
    run(compiler, "/Qp", f"/DVersion={VERSION}", f"/DSetupName={name}", f"/DPayload={payload}",
        f"/DOut={out}", f"/DRedist={CACHE / 'vc_redist.x64.exe'}", f"/Svrm={sign_command}", RELEASE / "VRM.iss")
    installer = out / (name + ".exe")
    if not args.test:
        run(args.signtool, "verify", "/pa", "/all", installer)
    installer_hash = digest(installer)
    installer.with_suffix(".sha256").write_text(f"{installer_hash}  {installer.name}\n")
    report = {"built_utc": datetime.now(timezone.utc).isoformat(),
              "installer": installer.name, "installer_sha256": installer_hash,
              "components_sha256": digest(payload / "components.json"),
              "signing": "local test" if args.test else "publisher",
              "signer_thumbprint": args.thumbprint, "checks": checks,
              "physical_pc_acceptance": "untested"}
    report_file = out / (name + "-build-results.json")
    report_file.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    # Package the measurement harness separately for testers using the installed binary.
    with tempfile.TemporaryDirectory(dir=CACHE, prefix="qualification-") as temp:
        kit = Path(temp)
        run("dotnet", "restore", "benchmarks/desktop/DesktopMotion.csproj", "-r", "win-x64", "--locked-mode")
        run("dotnet", "publish", "benchmarks/desktop/DesktopMotion.csproj", "-c", "Release", "-r", "win-x64",
            "--self-contained", "true", "--no-restore", "-o", kit / "motion", "-p:DebugType=None")
        run(*signer, kit / "motion/DesktopMotion.exe")
        shutil.copy2(ROOT / "benchmarks/desktop/verify.py", kit)
        shutil.copy2(RELEASE / "ACCEPTANCE.md", kit)
        shutil.copy2(RELEASE / "Measure.cmd", kit)
        shutil.copy2(RELEASE / "verify_install.py", kit)
        shutil.copy2(report_file, kit / "build-results.json")
        shutil.copytree(notices, kit / "notices")
        archive = Path(shutil.make_archive(str(out / (name + "-qualification")), "zip", kit))
        archive.with_suffix(".sha256").write_text(f"{digest(archive)}  {archive.name}\n")
    return installer.name, installer_hash


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--signtool", required=True)
    parser.add_argument("--thumbprint", required=True)
    parser.add_argument("--test", action="store_true")
    args = parser.parse_args()
    CACHE.mkdir(parents=True, exist_ok=True)
    releases = ROOT / "bin/releases"
    releases.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=CACHE, prefix="payload-") as folder:
        with tempfile.TemporaryDirectory(dir=CACHE, prefix="release-") as staging:
            output = Path(staging) / "artifacts"
            output.mkdir()
            filename, checksum = build(args, Path(folder), output)
            destination = releases / checksum
            output.rename(destination)
            print(destination / filename)
