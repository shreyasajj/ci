"""Package a Home Assistant custom integration as a HACS zip release asset."""

import argparse
import json
import zipfile
from pathlib import Path, PurePosixPath

FIXED_DATE = (2020, 1, 1, 0, 0, 0)


def find_component(root: Path) -> Path:
    """Return the single integration directory under root/custom_components."""
    base = root / "custom_components"
    found = (
        sorted(p for p in base.iterdir() if p.is_dir() and p.name != "__pycache__") if base.is_dir() else []
    )
    if len(found) != 1:
        names = ", ".join(p.name for p in found) or "nothing"
        raise SystemExit(f"Expected exactly one directory in {base}, found {names}")
    if not (found[0] / "manifest.json").is_file():
        raise SystemExit(f"{found[0]} has no manifest.json; it is not a Home Assistant integration")
    return found[0]


def stamp_manifest(text: str, version: str) -> str:
    """Set the manifest version, keeping key order."""
    data = json.loads(text)
    data["version"] = version
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


def zip_name(root: Path, component: Path) -> str:
    """The hacs.json filename if set, else <component>.zip."""
    hacs = root / "hacs.json"
    if hacs.is_file():
        try:
            data = json.loads(hacs.read_text(encoding="utf-8"))
        except (OSError, ValueError) as err:
            raise SystemExit(f"Cannot read {hacs}: {err}") from err
        if not isinstance(data, dict):
            raise SystemExit(f"{hacs} must contain a JSON object")
        name = data.get("filename")
        if name is not None:
            if not (
                isinstance(name, str)
                and name.endswith(".zip")
                and name not in (".zip",)
                and name == PurePosixPath(name).name
                and "\\" not in name
            ):
                raise SystemExit(f"{hacs}: filename must be a plain file name ending in .zip, got {name!r}")
            return name
    return f"{component.name}.zip"


def build_zip(component: Path, version: str, dest: Path, name: str | None = None) -> Path:
    """Zip the component files at the archive root, reproducibly, with the version stamped."""
    out = dest / (name or f"{component.name}.zip")
    files = sorted(
        (p for p in component.rglob("*") if p.is_file()),
        key=lambda p: p.relative_to(component).as_posix(),
    )
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for path in files:
            rel = path.relative_to(component)
            if "__pycache__" in rel.parts or path.suffix == ".pyc":
                continue
            data = path.read_bytes()
            if rel.as_posix() == "manifest.json":
                data = stamp_manifest(data.decode("utf-8"), version).encode("utf-8")
            info = zipfile.ZipInfo(rel.as_posix(), FIXED_DATE)
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            z.writestr(info, data)
    return out


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--root", default=".", type=Path)
    args = parser.parse_args(argv)
    component = find_component(args.root)
    args.out.mkdir(parents=True, exist_ok=True)
    print(build_zip(component, args.version, args.out, zip_name(args.root, component)))


if __name__ == "__main__":
    main()
