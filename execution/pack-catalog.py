"""Build Anomaly catalog ZIPs and an index from the Windows runtime package."""
import argparse
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile


ROOT = Path(__file__).resolve().parents[1]
PROJECT = "NTE-Balatrolike-Bot"
REPO = f"https://github.com/DIEtype/{PROJECT}"
PLUGINS = {
    "trainer": ("NTEBalatroLikeTrainer", "打开黑羽策略训练面板即可启动桌面助手和桌宠。请一同安装并启用 Balatro 手牌采集。"),
    "collector": ("NTEBalatroLikeCollector", "与黑羽策略训练配套。先启用手牌采集，再打开训练器。"),
}


def write_package(output, members):
    checksums = {}
    expanded = 0
    with ZipFile(output, "w", ZIP_DEFLATED, compresslevel=5) as package:
        for name, data in members:
            path = PurePosixPath(name)
            if path.is_absolute() or ".." in path.parts or ":" in name or "\\" in name:
                raise ValueError(f"无效的 ZIP 路径：{name}")
            key = name.casefold()
            if key in checksums:
                raise ValueError(f"重复 ZIP 路径：{name}")
            checksums[key] = f"{sha256(data).hexdigest()}  {name}\n"
            expanded += len(data)
            package.writestr(name, data, compress_type=ZIP_STORED if path.suffix == '.zip' else ZIP_DEFLATED)
        checksum_text = "".join(checksums[key] for key in sorted(checksums)).encode("utf-8")
        package.writestr("package.sha256", checksum_text)
        expanded += len(checksum_text)
    if len(checksums) + 1 > 8192 or expanded > 512 * 1024**2 or output.stat().st_size > 128 * 1024**2:
        raise ValueError(f"ZIP 超出 Anomaly 插件安装限制：{output}")


def runtime_files(windows):
    prefix = f"{PROJECT}/"
    for item in windows.infolist():
        name = item.filename.removeprefix(prefix)
        if item.is_dir() or name == item.filename:
            continue
        if name.startswith("runtime/python/"):
            yield name.removeprefix("runtime/"), windows.read(item)
        elif name.startswith(("execution/trainer/", "execution/vendor/", "simulation/candidate/",
                              "simulation/simulator/", "live2d/pet/")):
            yield f"app/{name}", windows.read(item)


def desktop_zip(windows):
    buffer = BytesIO()
    with ZipFile(buffer, "w", ZIP_DEFLATED, compresslevel=5) as archive:
        for name, data in runtime_files(windows):
            archive.writestr(name, data)
    return buffer.getvalue()


def pack(windows_zip, destination):
    destination.mkdir(parents=True, exist_ok=True)
    entries = []
    trainer = json.loads((ROOT / "execution/trainer/manifest.json").read_bytes())
    tag = f"anomaly-v{trainer['version']}"
    with ZipFile(windows_zip) as windows:
        for role, (directory, detail) in PLUGINS.items():
            native = f"{PROJECT}/dist/{directory}/"
            manifest_data = windows.read(native + "manifest.json")
            manifest = json.loads(manifest_data)
            if manifest != json.loads((ROOT / "execution" / role / "manifest.json").read_bytes()):
                raise ValueError(f"请用当前源码重建 Windows 运行包：{directory}")
            members = [
                ("manifest.json", manifest_data),
                (manifest["entry"], windows.read(native + manifest["entry"])),
                ("LICENSE", windows.read(f"{PROJECT}/LICENSE")),
                ("THIRD_PARTY.md", windows.read(f"{PROJECT}/THIRD_PARTY.md")),
            ]
            if role == "trainer":
                windows.getinfo(f"{PROJECT}/execution/trainer/trainer_gui.py")
                windows.getinfo(f"{PROJECT}/runtime/python/pythonw.exe")
                bootstrap = (ROOT / "dist/desktop-bootstrap.exe").read_bytes()
                members.extend([("assets/desktop/bootstrap.exe", bootstrap),
                                ("assets/desktop/desktop.zip", desktop_zip(windows))])
            output = destination / f"{manifest['id']}-{manifest['version']}.zip"
            write_package(output, members)
            entries.append({
                "Name": manifest["name"], "InternalName": manifest["id"],
                "Version": manifest["version"], "Author": manifest["author"],
                "Punchline": manifest["description"], "Description": detail,
                "Games": manifest["games"], "ApiMajor": manifest["api"]["major"],
                "RepoUrl": REPO, "AcceptsFeedback": True,
                "DownloadLinkInstall": f"{REPO}/releases/download/{tag}/{output.name}",
            })
            print(output.name, flush=True)
    (destination / "pluginmaster.json").write_text(
        json.dumps(entries, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--windows-zip", type=Path, default=ROOT / "dist" / f"{PROJECT}-Windows-x64.zip")
    cli.add_argument("--output", type=Path, default=ROOT / "dist/catalog")
    args = cli.parse_args()
    pack(args.windows_zip, args.output)
