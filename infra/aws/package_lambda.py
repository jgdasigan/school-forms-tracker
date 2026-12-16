import shutil
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

INFRA = Path(__file__).resolve().parent
BACKEND = INFRA.parents[1] / "backend"
BUILD = INFRA / ".build"
ZIP_NAME = "smart-api.zip"


def build_lambda() -> Path:
    BUILD.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=BUILD) as temporary_directory:
        workspace = Path(temporary_directory)
        package = workspace / "package"
        subprocess.run(
            [
                sys.executable, "-m", "pip", "install", "--disable-pip-version-check",
                "--only-binary=:all:", "--ignore-installed", "--no-compile", "--no-warn-conflicts",
                "--platform", "manylinux_2_34_x86_64",
                "--platform", "manylinux_2_28_x86_64",
                "--platform", "manylinux_2_17_x86_64",
                "--platform", "manylinux2014_x86_64",
                "--implementation", "cp", "--python-version", "3.12", "--abi", "cp312",
                "--requirement", str(BACKEND / "requirements-lambda.txt"),
                "--target", str(package),
            ],
            check=True,
        )
        shutil.copytree(
            BACKEND / "app", package / "app",
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".env", ".env.*", "*.db", "*.db-*"),
        )
        shutil.copyfile(BACKEND / "lambda_handler.py", package / "lambda_handler.py")

        archive_path = workspace / ZIP_NAME
        with ZipFile(archive_path, "w") as archive:
            for path in sorted(package.rglob("*")):
                relative_path = path.relative_to(package)
                # Keep the Terraform hash stable when only local file timestamps change.
                if path.is_file() and path.suffix != ".pyc" and relative_path.parts[0] not in {"bin", "Scripts"}:
                    entry = ZipInfo(relative_path.as_posix())
                    entry.create_system = 3
                    entry.external_attr = 0o100644 << 16
                    archive.writestr(entry, path.read_bytes(), compress_type=ZIP_DEFLATED)

        if archive_path.stat().st_size > 50 * 1024**2:
            raise SystemExit("Package exceeds the 50 MiB direct Lambda upload limit.")
        return archive_path.replace(BUILD / ZIP_NAME)


if __name__ == "__main__":
    print(f"Built {build_lambda()}")
