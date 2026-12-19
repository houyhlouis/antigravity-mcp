"""Build and inspect release archives and exercise the installed console command."""

import argparse
import ast
import base64
import configparser
import csv
import email.parser
import hashlib
import importlib.util
import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import zipfile
from pathlib import Path, PurePosixPath, PureWindowsPath

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from antigravity_local_mcp import __version__

PACKAGE = "antigravity_local_mcp"
PROJECT = "antigravity-local-mcp"
INIT = PACKAGE + "/__init__.py"
PROJECT_FILES = {"LICENSE", "MANIFEST.in", "README.md", "pyproject.toml"}
SOURCES = PACKAGE + ".egg-info/SOURCES.txt"
WHEEL_FILES = {"METADATA", "WHEEL", "RECORD", "entry_points.txt", "top_level.txt", "licenses/LICENSE"}
EXCLUDED = {".handoff", ".tmp", "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache",
            ".cache", ".tox", ".nox", ".venv", ".git", ".aws", ".gemini", ".ssh"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def safe_member(name):
    """Check the original components before a path library can normalize them."""
    name = name.removesuffix("/")
    parts = name.split("/")
    require(not any(p in ("", ".", "..") or ":" in p for p in parts) and "\\" not in name and "\0" not in name
            and not PureWindowsPath(name).drive, f"Unsafe archive path {name!r}")
    path = PurePosixPath(name)
    require(not EXCLUDED.intersection(p.lower() for p in parts)
            and path.suffix.lower() not in {".pyc", ".pyo"}, f"Excluded archive member {name!r}")
    return path


def module_version(source):
    for node in ast.parse(source).body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "__version__" for t in node.targets):
            version = ast.literal_eval(node.value)
            require(isinstance(version, str), "Invalid package version")
            return version
    raise ValueError("Missing package __version__")


def check_project(data, version):
    project = tomllib.loads(data.decode("utf-8"))["project"]
    require(project.get("name") == PROJECT and project.get("version") == version, "Project name/version mismatch")
    require(project.get("requires-python") == ">=3.11", "Unexpected Python requirement")
    require(project.get("license") == "MIT" and project.get("license-files") == ["LICENSE"], "Invalid project license")
    require(not project.get("dependencies") and not project.get("optional-dependencies"), "Unexpected runtime dependencies")
    require(project.get("scripts") == {PROJECT: PACKAGE + ".cli:main"} and not project.get("gui-scripts")
            and not project.get("entry-points"), "Invalid console entry point")


def check_metadata(data, version):
    metadata = email.parser.BytesParser().parsebytes(data, headersonly=True)
    formats = metadata.get_all("Metadata-Version", [])
    require(len(formats) == 1 and isinstance(formats[0], str) and formats[0].startswith("2.") and formats[0][2:].isdigit()
            and int(formats[0][2:]) >= 4, "Expected distribution metadata 2.4 or newer")
    require(not metadata.defects and metadata.get_all("Name") == [PROJECT] and metadata.get_all("Version") == [version],
            "Distribution metadata name/version mismatch")
    require(metadata.get_all("License-Expression") == ["MIT"] and metadata.get_all("License-File") == ["LICENSE"],
            "Invalid license metadata")
    require(metadata.get_all("Requires-Python") == [">=3.11"], "Unexpected Python requirement in metadata")
    require(not metadata.get_all("Requires-Dist"), "Unexpected runtime dependencies in metadata")


def expected_modules(root=ROOT):
    """Use declared modules even when a checkout contains other Python files."""
    with (root / "pyproject.toml").open("rb") as stream:
        declared = tomllib.load(stream)["tool"]["setuptools"]["py-modules"]
    modules = {INIT}
    for module in declared:
        package, _, name = module.partition(".")
        require(package == PACKAGE and name.isidentifier(), f"Invalid release module {module!r}")
        modules.add(f"{PACKAGE}/{name}.py")
    require(len(modules) == len(declared) + 1 and {PACKAGE + "/cli.py", PACKAGE + "/__main__.py"} <= modules,
            "Duplicate release module or missing entry point")
    return modules


def build_files(root=ROOT):
    return PROJECT_FILES | expected_modules(root)


def release_version(root=ROOT):
    for name in build_files(root):
        source = root / name
        require(source.is_file() and not source.is_symlink() and not source.parent.is_symlink(),
                f"Missing or linked source file {name}")
    check_project((root / "pyproject.toml").read_bytes(), __version__)
    require(module_version((root / INIT).read_bytes()) == __version__, "Source package version mismatch")
    return __version__


def _small(stream):
    with stream:
        data = stream.read((1 << 20) + 1)
    require(len(data) <= 1 << 20, "Oversized package member")
    return data


def check_members(kind, entries, expected):
    directories = {str(p) for name in expected for p in PurePosixPath(name).parents}
    seen, files = set(), set()
    for raw_name, directory in entries:
        name = str(safe_member(raw_name))
        require(name.casefold() not in seen, f"Duplicate {kind} member {name}")
        seen.add(name.casefold())
        require(name in (directories if directory else expected), f"Unexpected {kind} member {name}")
        if not directory:
            files.add(name)
    require(files == expected, f"Missing {kind} files: " + ", ".join(sorted(expected - files)))


def wheel_members(archive):
    for item in archive.infolist():
        # ZipInfo normalizes backslashes on Windows and truncates names at NUL.
        kind = stat.S_IFMT(item.external_attr >> 16)
        require(item.orig_filename == item.filename and kind in (0, stat.S_IFDIR if item.is_dir() else stat.S_IFREG)
                and (not item.file_size if item.is_dir() else not item.external_attr & stat.FILE_ATTRIBUTE_DIRECTORY),
                "Invalid wheel member " + repr(item.orig_filename))
        yield item.filename, item.is_dir()


def sdist_members(archive):
    for item in archive:
        require(item.type in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE) and not item.linkname
                and item.sparse is None and (not item.size if item.isdir() else not item.name.endswith("/")),
                "Invalid sdist member " + repr(item.name))
        yield item.name, item.isdir()


def check_record(read, record, expected):
    rows = list(csv.reader(read(record).decode().splitlines()))
    require(len(rows) == len(expected) and all(len(row) == 3 for row in rows)
            and {row[0] for row in rows} == expected, "Incorrect wheel RECORD file list")
    for name, digest, size in rows:
        if name == record:
            require(not digest and not size, "Invalid wheel RECORD self-reference")
            continue
        content = read(name)
        encoded = base64.urlsafe_b64encode(hashlib.sha256(content).digest()).rstrip(b"=").decode()
        require(digest == "sha256=" + encoded and size == str(len(content)), "Incorrect wheel RECORD for " + name)


def check_config(data, section, expected):
    config = configparser.ConfigParser(interpolation=None)
    config.optionxform = str
    config.read_string(data.decode())
    require(config.sections() == [section] and not config.defaults() and dict(config[section]) == expected,
            "Unexpected " + section + " configuration")


def inspect_wheel(path, version, modules=None, *, root=ROOT):
    modules = expected_modules(root) if modules is None else modules
    dist = f"{PACKAGE}-{version}.dist-info/"
    expected = set(modules) | {dist + name for name in WHEEL_FILES}
    with zipfile.ZipFile(path) as archive:
        def read(name):
            return _small(archive.open(name))

        check_members("wheel", wheel_members(archive), expected)
        check_metadata(read(dist + "METADATA"), version)
        require(module_version(read(INIT)) == version, "Wheel package version mismatch")
        check_config(read(dist + "entry_points.txt"), "console_scripts", {PROJECT: PACKAGE + ".cli:main"})
        require(read(dist + "top_level.txt").decode().splitlines() == [PACKAGE], "Invalid wheel top-level package")
        wheel = email.parser.BytesParser().parsebytes(read(dist + "WHEEL"), headersonly=True)
        require(not wheel.defects and wheel.get_all("Wheel-Version") == ["1.0"]
                and wheel.get_all("Root-Is-Purelib") == ["true"] and wheel.get_all("Tag") == ["py3-none-any"],
                "Invalid WHEEL metadata")
        require(read(dist + "licenses/LICENSE") == (root / "LICENSE").read_bytes(), "Wheel license mismatch")
        for name in modules:
            require(read(name) == (root / name).read_bytes(), "Wheel source mismatch " + name)
        check_record(read, dist + "RECORD", expected)


def inspect_sdist(path, version, modules=None, *, root=ROOT):
    modules = expected_modules(root) if modules is None else modules
    sources = set(modules) | PROJECT_FILES
    prefix = f"{PACKAGE}-{version}/"
    expected = {prefix + name for name in sources | {"PKG-INFO", SOURCES, "setup.cfg"}}
    with tarfile.open(path, "r:gz") as archive:
        def read(name):
            return _small(archive.extractfile(prefix + name))

        check_members("sdist", sdist_members(archive), expected)
        check_metadata(read("PKG-INFO"), version)
        check_project(read("pyproject.toml"), version)
        require(module_version(read(INIT)) == version, "Sdist package version mismatch")
        check_config(read("setup.cfg"), "egg_info", {"tag_build": "", "tag_date": "0"})
        require(sorted(read(SOURCES).decode().splitlines()) == sorted(sources), "Incorrect sdist SOURCES.txt")
        for name in sources:
            require(read(name) == (root / name).read_bytes(), "Sdist source mismatch " + name)


def offline_env():
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("PIP_")}
    env.update(PIP_NO_INDEX="1", PIP_DISABLE_PIP_VERSION_CHECK="1", PIP_CONFIG_FILE=os.devnull)
    env.pop("PYTHONPATH", None)
    env.pop("PYTHONHOME", None)
    return env


def install_wheel(wheel, directory, env):
    target = directory / "venv"
    subprocess.run([sys.executable, "-m", "venv", str(target)], env=env, cwd=directory, check=True, timeout=120)
    if sys.platform == "win32":
        python, command = target / "Scripts/python.exe", target / ("Scripts/" + PROJECT + ".exe")
    else:
        python, command = target / "bin/python", target / ("bin/" + PROJECT)
    subprocess.run([str(python), "-m", "pip", "install", "--no-index", "--no-deps", str(wheel)],
                   cwd=directory, env=env, check=True, timeout=120)
    return python, command


def check_install(wheel, directory, env, version):
    from scripts.release_smoke import check_source_zip, check_stdio

    python, command = install_wheel(wheel, directory, env)
    result = subprocess.run([str(command), "--version"], cwd=directory, env=env, check=True,
                            capture_output=True, text=True, timeout=15)
    require(result.stdout.strip() == version, "Installed console reported a different version")
    # Exercise the installed console and module without the checkout on sys.path.
    subprocess.run([str(python), "-I", str(ROOT / "tests" / "test_operator.py"), str(command)],
                   cwd=directory, env=env, check=True, timeout=120)
    check_stdio([str(command)], directory, version, label="wheel")
    check_source_zip(directory, version)


def check(*, require_build=False, require_install=False):
    release_version()
    if importlib.util.find_spec("build") is None:
        print(("FAIL" if require_build or require_install else "SKIP") + " build: install the build frontend")
        return int(require_build or require_install)
    from scripts.release_smoke import isolated_env

    with tempfile.TemporaryDirectory(prefix="agy-release-", dir=os.environ.get("AGY_MCP_TEST_TMP")) as tmp:
        directory = Path(tmp).resolve()
        env = isolated_env(directory)
        # Keep operator fixtures at the original depth for Unix socket path limits.
        env["AGY_MCP_TEST_TMP"] = str(directory.parent)
        dist = directory / "dist"
        # Setuptools can reuse stale build/lib and egg-info contents in an existing checkout.
        source = directory / "source"
        (source / PACKAGE).mkdir(parents=True)
        for name in build_files():
            shutil.copyfile(ROOT / name, source / name)
        subprocess.run([sys.executable, "-m", "build", "--no-isolation", "--outdir", str(dist), str(source)],
                       cwd=directory, env=env, check=True, timeout=180)
        wheels, sdists = sorted(dist.glob("*.whl")), sorted(dist.glob("*.tar.gz"))
        require(len(wheels) == len(sdists) == 1 and len(list(dist.iterdir())) == 2, "Expected one wheel and one sdist")
        require(wheels[0].name == f"{PACKAGE}-{__version__}-py3-none-any.whl" and
                sdists[0].name == f"{PACKAGE}-{__version__}.tar.gz",
                "Distribution filename name/version mismatch")
        modules = expected_modules(ROOT)
        inspect_wheel(wheels[0], __version__, modules)
        print("PASS wheel", wheels[0].name)
        inspect_sdist(sdists[0], __version__, modules)
        print("PASS sdist", sdists[0].name)
        if require_install:
            check_install(wheels[0], directory, env, __version__)
            print("PASS installed console", __version__)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--require-build", action="store_true")
    parser.add_argument("--require-install", action="store_true")
    args = parser.parse_args(argv)
    try:
        return check(require_build=args.require_build, require_install=args.require_install)
    except (OSError, ValueError, SyntaxError, KeyError, configparser.Error, csv.Error, tarfile.TarError,
            zipfile.BadZipFile, subprocess.SubprocessError) as exc:
        print("FAIL release check:", exc, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
