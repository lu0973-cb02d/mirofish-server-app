"""The recommendation model behind the Twitter-style feed (Twitter/twhin-bert-base, about 1.1 GB).

OASIS downloads it from Hugging Face on first use. When that fails it logs an error nobody
sees and every agent gets an empty feed, so MiroFish checks for the model up front.

    python recsys_model.py --check       exit 0 when the model is already here
    python recsys_model.py --download    fetch it if needed, exit 0 on success

``HF_HOME`` chooses where it is stored, ``HF_ENDPOINT`` a mirror to fetch it from.
"""

from __future__ import annotations

import argparse
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Optional

REPO = "Twitter/twhin-bert-base"
_WEIGHTS = ("model.safetensors", "pytorch_model.bin")
_FILES = ("config.json", "tokenizer.json", "tokenizer_config.json", "special_tokens_map.json", "model.safetensors")


def cache_dir() -> Path:
    """Where huggingface_hub keeps models, worked out without importing it."""
    explicit = os.environ.get("HF_HUB_CACHE") or os.environ.get("HUGGINGFACE_HUB_CACHE")
    if explicit:
        return Path(explicit).expanduser()
    base = os.environ.get("XDG_CACHE_HOME") or "~/.cache"
    return Path(os.environ.get("HF_HOME") or f"{base}/huggingface").expanduser() / "hub"


def local_copy() -> Optional[Path]:
    """The folder with a complete download, or None.

    Load the model from this folder. Loaded by its name, transformers asks Hugging Face about it
    every time and fails without a connection, however complete the cache is.
    """
    snapshots = cache_dir() / ("models--" + REPO.replace("/", "--")) / "snapshots"
    try:
        revisions = list(snapshots.iterdir())
    except OSError:
        return None
    # exists() follows the links into blobs/, so an interrupted download does not count.
    return next((revision for revision in revisions
                 if (revision / "config.json").exists() and (revision / "tokenizer.json").exists()
                 and any((revision / name).exists() for name in _WEIGHTS)), None)


def is_reachable(timeout: float = 10) -> bool:
    """A quick look before committing to a 1.1 GB download."""
    endpoint = (os.environ.get("HF_ENDPOINT") or "https://huggingface.co").rstrip("/")
    request = urllib.request.Request(f"{endpoint}/{REPO}/resolve/main/config.json",
                                     headers={"User-Agent": "MiroFish"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status == 200
    except (OSError, ValueError, urllib.error.URLError):
        return False


def download() -> Optional[Path]:
    from huggingface_hub import snapshot_download

    snapshot_download(REPO, allow_patterns=list(_FILES))
    return local_copy()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--check", action="store_true")
    action.add_argument("--download", action="store_true")
    args = parser.parse_args()
    if local_copy():
        print(f"推荐模型已就绪：{cache_dir()}")
        return 0
    if args.check:
        print("推荐模型还没有下载。")
        return 1
    if not is_reachable():
        print("连不上模型下载地址。国内服务器可以设置环境变量 HF_ENDPOINT 使用镜像。", file=sys.stderr)
        return 1
    try:
        ready = download()
    except Exception as error:
        print(f"推荐模型下载失败：{error}", file=sys.stderr)
        return 1
    print("推荐模型下载完成。" if ready else "下载结束，但文件不完整，请重试。")
    return 0 if ready else 1


if __name__ == "__main__":
    sys.exit(main())
