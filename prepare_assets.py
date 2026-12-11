"""Provision pinned research assets explicitly, without including them in Git."""

import argparse
from pathlib import Path
import subprocess
import tempfile
from urllib.request import urlopen

from north_analysis import sha256_file
from north_backend import ASSETS, EXPECTED_WEIGHTS

SOURCES = {
    "OrienterNet": ("https://github.com/facebookresearch/OrienterNet.git",
                    "0280b6e248046dc7d714801d7d0651a162fd5a63"),
    "PerspectiveFields": ("https://github.com/jinlinyi/PerspectiveFields.git",
                          "d54be737d6eacfb9d39a2b7079a494924b45bb6c"),
}
WEIGHTS = {
    "orienternet_mgl.ckpt": "https://cvg-data.inf.ethz.ch/OrienterNet_CVPR2023/orienternet_mgl.ckpt",
    "paramnet_360cities_edina_rpf.pth": "https://huggingface.co/spaces/jinlinyi/PerspectiveFields/resolve/main/models/paramnet_360cities_edina_rpf.pth",
}


def verify_source(path, commit):
    actual = subprocess.run(["git", "rev-parse", "HEAD"], cwd=path, check=True,
                            capture_output=True, text=True).stdout.strip()
    if actual != commit or subprocess.run(["git", "diff", "--quiet", "HEAD"], cwd=path).returncode:
        raise ValueError("Source commit differs or tracked sources are modified: " + path.name)


def prepare(from_dir=None, download=False):
    if bool(from_dir) == bool(download):
        raise ValueError("Choose --from-dir or --download")
    origin = Path(from_dir).expanduser().resolve() if from_dir else None
    ASSETS.mkdir(exist_ok=True)
    for name, (url, commit) in SOURCES.items():
        target = ASSETS / name
        if not target.exists():
            if origin:
                verify_source(origin / name, commit)
                target.symlink_to(origin / name, target_is_directory=True)
            else:
                subprocess.run(["git", "clone", "--no-checkout", url, str(target)], check=True)
                subprocess.run(["git", "checkout", "--detach", commit], cwd=target, check=True)
        verify_source(target, commit)
    model_dir = ASSETS / "models"
    model_dir.mkdir(exist_ok=True)
    for name, url in WEIGHTS.items():
        target = model_dir / name
        if not target.exists():
            if origin:
                source = origin / "models" / name
                if sha256_file(source) != EXPECTED_WEIGHTS[name]:
                    raise ValueError("Unexpected local weight hash: " + name)
                target.symlink_to(source)
            else:
                print("Downloading " + name + " (research license; see THIRD_PARTY.md)", flush=True)
                temporary = None
                try:
                    with tempfile.NamedTemporaryFile(dir=model_dir, delete=False) as stream:
                        temporary = Path(stream.name)
                        with urlopen(url, timeout=60) as response:
                            while block := response.read(1024 * 1024):
                                stream.write(block)
                    if sha256_file(temporary) != EXPECTED_WEIGHTS[name]:
                        raise ValueError("Downloaded weight hash mismatch: " + name)
                    temporary.replace(target)
                finally:
                    if temporary and temporary.exists():
                        temporary.unlink()
        if sha256_file(target) != EXPECTED_WEIGHTS[name]:
            raise ValueError("Weight hash mismatch: " + name)
    cache = ASSETS / "torch-cache/hub/checkpoints"
    cache.mkdir(parents=True, exist_ok=True)
    name = "paramnet_360cities_edina_rpf.pth"
    if not (cache / name).exists():
        (cache / name).symlink_to(model_dir / name)
    if sha256_file(cache / name) != EXPECTED_WEIGHTS[name]:
        raise ValueError("Existing cache differs from declared weights")
    print("Research sources and weight hashes verified. No camera was contacted.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--from-dir", help="Existing local vision-test asset directory")
    group.add_argument("--download", action="store_true", help="Fetch official sources and about 1.4 GB of weights")
    args = parser.parse_args()
    prepare(args.from_dir, args.download)
