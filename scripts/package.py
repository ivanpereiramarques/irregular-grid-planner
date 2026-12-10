"""Build the installable QGIS plugin from this checkout."""
from configparser import ConfigParser
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


def main():
    root = Path(__file__).resolve().parents[1]
    plugin = root / "irregular_grid_planner"
    metadata = ConfigParser(interpolation=None)
    metadata.read(plugin / "metadata.txt", encoding="utf-8")
    version = metadata["general"]["version"]
    output = root / "dist" / f"{plugin.name}-{version}.zip"
    output.parent.mkdir(exist_ok=True)
    files = sorted(plugin.glob("*.py"))
    files.extend(plugin / name for name in ("icon.svg", "metadata.txt", "pt_BR.json"))
    files.extend(root / name for name in ("README.md", "LICENSE", "CITATION.cff"))
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        for source in files:
            archive.write(source, f"{plugin.name}/{source.name}")
    print(output)


if __name__ == "__main__":
    main()
