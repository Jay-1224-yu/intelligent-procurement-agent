import hashlib
import shutil
import tarfile
import urllib.request
import zipfile

import certifi

from backend.settings import PROJECT_ROOT


def verified_asset(path, url, expected):
    candidate = path if path.exists() else path.with_name(path.name + ".part")
    if candidate != path:
        urllib.request.urlretrieve(url, candidate)
    with candidate.open("rb") as source:
        actual = hashlib.file_digest(source, "sha256").hexdigest()
    if actual != expected:
        raise ValueError(f"{path.name} SHA256 校验失败")
    if candidate != path:
        candidate.replace(path)
    return path


def main():
    directory = PROJECT_ROOT / "runtime/qdrant"
    directory.mkdir(parents=True, exist_ok=True)
    archive = verified_asset(
        directory / "qdrant-v1.20.3-linux.tar.gz",
        "https://github.com/qdrant/qdrant/releases/download/v1.20.3/qdrant-x86_64-unknown-linux-musl.tar.gz",
        "3d0dc4b50492afa37fb4657a605211e86c8e4c9ba53f31161f72ed5c60fc24a2",
    )
    dashboard = verified_asset(
        directory / "dashboard-v0.2.21.zip",
        "https://github.com/qdrant/qdrant-web-ui/releases/download/v0.2.21/dist-qdrant.zip",
        "04394a5ea0c3f508a689ea0e03a92b5b48a560daa779800f0ce9fe6ff1388a63",
    )
    schema = verified_asset(
        directory / "api-v1.20.3.json",
        "https://raw.githubusercontent.com/qdrant/qdrant/v1.20.3/docs/redoc/master/openapi.json",
        "8f726528b14ed2dcb81311ec6f7e51c54be0ab5233da007c8c247ac759b7f2b2",
    )
    destination = directory / "linux"
    destination.mkdir(exist_ok=True)
    with tarfile.open(archive) as package:
        member = next(member for member in package.getmembers() if member.name in ("qdrant", "./qdrant") and member.isfile())
        with package.extractfile(member) as source, (destination / "qdrant").open("wb") as target:
            shutil.copyfileobj(source, target)
    shutil.copyfile(certifi.where(), destination / "ca-certificates.crt")
    with zipfile.ZipFile(dashboard) as package:
        package.getinfo("dist/index.html")
        package.extractall(destination / "static-build")
    static = destination / "static-build" / "dist"
    shutil.copyfile(schema, static / "openapi.json")
    print("Qdrant v1.20.3 和 Web UI v0.2.21 校验通过，Docker 构建文件已准备。")


if __name__ == "__main__":
    main()
