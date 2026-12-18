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
LAMBDA_SOURCES = (
    "lambda_handler.py",
    "app/academic_year.py",
    "app/assets/sf1.pdf",
    "app/assets/sf10.json",
    "app/assets/sf10.pdf",
    "app/assets/sf9.json",
    "app/assets/sf9.pdf",
    "app/attendance.py",
    "app/aws_academic.py",
    "app/aws_academic_domain.py",
    "app/aws_academic_imports.py",
    "app/aws_academic_storage.py",
    "app/aws_errors.py",
    "app/aws_files.py",
    "app/aws_forms.py",
    "app/aws_planner.py",
    "app/aws_planner_lessons.py",
    "app/aws_release_storage.py",
    "app/aws_releases.py",
    "app/aws_spreadsheets.py",
    "app/aws_staff.py",
    "app/aws_staff_directory.py",
    "app/aws_transfers.py",
    "app/aws_workspace.py",
    "app/ecr.py",
    "app/file_limits.py",
    "app/form_documents.py",
    "app/http_responses.py",
    "app/lesson_files.py",
    "app/masterlist.py",
    "app/planner_domain.py",
    "app/release_domain.py",
    "app/sf1.py",
    "app/spreadsheets.py",
    "app/staff_domain.py",
)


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
        # Ship the DynamoDB handlers and their shared domain code, without the local SQL backend.
        for source in LAMBDA_SOURCES:
            target = package / source
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(BACKEND / source, target)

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
