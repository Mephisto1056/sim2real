"""
模块名称：src/simdeliver/warehouse/storage.py

功能概述：
    - 实现引擎二内容寻址对象存储抽象层（CAS Blob Store）与本地/S3 后端适配器
    - 相同 SHA256 的大体积贴图与网格文件在版本演进（如 v1.0.0 -> v1.1.0）时实现零重复存储
    - 支持将不可变版本快照从 CAS 池物化（materialize）到指定目标目录，供 Sample 切片与下载使用

对外接口清单 (Public Interfaces)：
    - Class `ObjectStoreBackend`: 抽象对象存储基类（`put_blob` / `get_blob` / `has_blob` / `materialize_snapshot`）
    - Class `LocalCASBackend`: 基于本地目录的 CAS 去重仓库（`blobs/<sha256[:2]>/<sha256>`）
    - Class `S3ObjectStoreBackend`: 基于 `s3://bucket/prefix` 的 MinIO / AWS S3 兼容适配器
    - Func `get_object_store(storage_uri: str | None = None) -> ObjectStoreBackend`: 根据 `STORAGE_URI` 实例化存储后端

独立运行方式 (Standalone Execution)：
    纯库模块，通过 import 调用。
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
from abc import ABC, abstractmethod
from pathlib import Path
from typing import BinaryIO

from simdeliver.config import get_settings
from simdeliver.models.manifest import Manifest

__all__ = [
    "ObjectStoreBackend",
    "LocalCASBackend",
    "S3ObjectStoreBackend",
    "compute_sha256_bytes",
    "compute_sha256_file",
    "get_object_store",
]

logger = logging.getLogger(__name__)


def compute_sha256_bytes(data: bytes) -> str:
    """计算字节序列的小写 64 位 SHA-256 摘要。"""
    return hashlib.sha256(data).hexdigest()


def compute_sha256_file(path: Path) -> str:
    """流式计算文件的小写 64 位 SHA-256 摘要，避免大文件一次性加载内存。"""
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


class ObjectStoreBackend(ABC):
    """内容寻址对象存储（CAS）与交付制品存储抽象接口。"""

    @abstractmethod
    def put_blob(self, sha256: str, data: bytes | BinaryIO) -> str:
        """按 SHA-256 幂等写入二进制对象，返回存储 URI。"""

    @abstractmethod
    def get_blob(self, sha256: str) -> bytes:
        """按 SHA-256 读取二进制对象内容。"""

    @abstractmethod
    def has_blob(self, sha256: str) -> bool:
        """判断指定 SHA-256 对象是否已存在于 CAS 池中。"""

    @abstractmethod
    def put_file(self, src_path: Path, expected_sha256: str | None = None) -> tuple[str, str]:
        """写入本地文件到 CAS 池，返回 `(sha256, blob_uri)`。"""

    @abstractmethod
    def put_artifact(self, rel_key: str, src_path: Path) -> str:
        """写入非内容寻址的交付制品（如 `.tar.gz` Sample 包或文档），返回制品 URI。"""

    @abstractmethod
    def get_artifact_path(self, artifact_uri: str) -> Path:
        """将制品 URI 解析为本地可读文件路径（必要时从远端拉取至缓存）。"""

    @abstractmethod
    def materialize_snapshot(
        self,
        manifest: Manifest,
        dest_dir: Path,
        extra_files: dict[str, str] | None = None,
    ) -> list[Path]:
        """按 Manifest 与附加文件 SHA-256 映射将不可变快照物化到目标目录。"""


class LocalCASBackend(ObjectStoreBackend):
    """本地文件系统内容寻址对象存储（默认落盘于 `warehouse_store/`）。"""

    def __init__(self, root_dir: Path) -> None:
        self.root_dir = root_dir.resolve()
        self.blobs_dir = self.root_dir / "blobs"
        self.snapshots_dir = self.root_dir / "snapshots"
        self.artifacts_dir = self.root_dir / "artifacts"
        self.blobs_dir.mkdir(parents=True, exist_ok=True)
        self.snapshots_dir.mkdir(parents=True, exist_ok=True)
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)

    def _blob_path(self, sha256: str) -> Path:
        normalized = sha256.lower()
        if len(normalized) != 64:
            raise ValueError(f"Invalid SHA-256 digest: {sha256}")
        # 采用两级前缀分桶（sha256[:2]），防止单目录文件数过多触发文件系统性能退化
        return self.blobs_dir / normalized[:2] / normalized

    def has_blob(self, sha256: str) -> bool:
        return self._blob_path(sha256).is_file()

    def put_blob(self, sha256: str, data: bytes | BinaryIO) -> str:
        target = self._blob_path(sha256)
        if target.is_file():
            # 内容寻址幂等去重：同哈希对象已存在时直接复用，零重复写入
            return f"cas://local/blobs/{sha256[:2]}/{sha256}"

        raw = data if isinstance(data, (bytes, bytearray)) else data.read()
        actual_sha = compute_sha256_bytes(bytes(raw))
        if actual_sha != sha256.lower():
            raise ValueError(f"SHA-256 mismatch: expected {sha256}, got {actual_sha}")

        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_target = target.with_suffix(".tmp")
        tmp_target.write_bytes(bytes(raw))
        tmp_target.replace(target)
        return f"cas://local/blobs/{sha256[:2]}/{sha256}"

    def put_file(self, src_path: Path, expected_sha256: str | None = None) -> tuple[str, str]:
        if not src_path.is_file():
            raise FileNotFoundError(f"Source file does not exist: {src_path}")
        actual_sha = compute_sha256_file(src_path)
        if expected_sha256 is not None and actual_sha != expected_sha256.lower():
            raise ValueError(f"File SHA-256 mismatch for {src_path}: {actual_sha} != {expected_sha256}")

        target = self._blob_path(actual_sha)
        if not target.is_file():
            target.parent.mkdir(parents=True, exist_ok=True)
            tmp_target = target.with_suffix(".tmp")
            shutil.copyfile(src_path, tmp_target)
            tmp_target.replace(target)
        return actual_sha, f"cas://local/blobs/{actual_sha[:2]}/{actual_sha}"

    def get_blob(self, sha256: str) -> bytes:
        target = self._blob_path(sha256)
        if not target.is_file():
            raise FileNotFoundError(f"Blob not found in CAS store: {sha256}")
        return target.read_bytes()

    def put_artifact(self, rel_key: str, src_path: Path) -> str:
        clean_key = rel_key.lstrip("/").replace("..", "_")
        target = (self.artifacts_dir / clean_key).resolve()
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src_path, target)
        return f"cas://local/artifacts/{clean_key}"

    def get_artifact_path(self, artifact_uri: str) -> Path:
        prefix = "cas://local/artifacts/"
        if artifact_uri.startswith(prefix):
            rel = artifact_uri[len(prefix):]
            path = (self.artifacts_dir / rel).resolve()
            if not path.is_file():
                raise FileNotFoundError(f"Artifact not found: {artifact_uri}")
            return path
        path = Path(artifact_uri).resolve()
        if not path.is_file():
            raise FileNotFoundError(f"Artifact not found: {artifact_uri}")
        return path

    def write_snapshot_index(self, asset_id: str, semver: str, file_hashes: dict[str, str]) -> str:
        """记录不可变版本快照的文件路径->SHA256 索引清单并返回快照 URI。"""
        import json

        snap_dir = self.snapshots_dir / asset_id / f"v{semver}"
        snap_dir.mkdir(parents=True, exist_ok=True)
        index_path = snap_dir / "snapshot_index.json"
        index_path.write_text(
            json.dumps({"asset_id": asset_id, "semver": semver, "files": file_hashes}, indent=2, sort_keys=True),
            encoding="utf-8",
        )
        return f"cas://local/snapshots/{asset_id}/v{semver}"

    def materialize_snapshot(
        self,
        manifest: Manifest,
        dest_dir: Path,
        extra_files: dict[str, str] | None = None,
    ) -> list[Path]:
        dest = dest_dir.resolve()
        dest.mkdir(parents=True, exist_ok=True)
        written: list[Path] = []

        file_map: dict[str, str] = {entry.path: entry.sha256 for entry in manifest.files}
        if extra_files:
            file_map.update(extra_files)

        for rel_path, sha256 in sorted(file_map.items()):
            out_path = (dest / rel_path).resolve()
            if not str(out_path).startswith(str(dest)):
                raise ValueError(f"Unsafe relative path in snapshot: {rel_path}")
            out_path.parent.mkdir(parents=True, exist_ok=True)
            blob_path = self._blob_path(sha256)
            if not blob_path.is_file():
                raise FileNotFoundError(f"Missing blob {sha256} for snapshot file {rel_path}")
            shutil.copyfile(blob_path, out_path)
            written.append(out_path)
        return written


class S3ObjectStoreBackend(ObjectStoreBackend):
    """兼容 MinIO / AWS S3 的对象存储后端（通过 `s3://bucket/prefix` 配置）。"""

    def __init__(self, bucket: str, prefix: str = "", cache_dir: Path | None = None) -> None:
        self.bucket = bucket
        self.prefix = prefix.strip("/")
        self.cache_dir = (cache_dir or (get_settings().project_root / ".s3_cache")).resolve()
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        try:
            import boto3  # type: ignore[import-not-found]
        except ImportError as exc:
            raise RuntimeError(
                "S3ObjectStoreBackend requires 'boto3' installed when STORAGE_URI uses s3://"
            ) from exc
        endpoint_url = os.getenv("S3_ENDPOINT_URL") or os.getenv("AWS_ENDPOINT_URL")
        self._client = boto3.client("s3", endpoint_url=endpoint_url)
        self._ensure_bucket_exists()

    def _ensure_bucket_exists(self) -> None:
        """若目标 S3 / MinIO Bucket 尚不存在则自动创建。"""
        try:
            self._client.head_bucket(Bucket=self.bucket)
        except Exception:
            self._client.create_bucket(Bucket=self.bucket)

    def _key(self, rel: str) -> str:
        return f"{self.prefix}/{rel}" if self.prefix else rel

    def has_blob(self, sha256: str) -> bool:
        key = self._key(f"blobs/{sha256[:2]}/{sha256}")
        try:
            self._client.head_object(Bucket=self.bucket, Key=key)
            return True
        except Exception:
            return False

    def put_blob(self, sha256: str, data: bytes | BinaryIO) -> str:
        key = self._key(f"blobs/{sha256[:2]}/{sha256}")
        if not self.has_blob(sha256):
            raw = data if isinstance(data, (bytes, bytearray)) else data.read()
            self._client.put_object(Bucket=self.bucket, Key=key, Body=bytes(raw))
        return f"s3://{self.bucket}/{key}"

    def put_file(self, src_path: Path, expected_sha256: str | None = None) -> tuple[str, str]:
        actual_sha = compute_sha256_file(src_path)
        if expected_sha256 is not None and actual_sha != expected_sha256.lower():
            raise ValueError(f"File SHA-256 mismatch for {src_path}")
        uri = self.put_blob(actual_sha, src_path.read_bytes())
        return actual_sha, uri

    def get_blob(self, sha256: str) -> bytes:
        key = self._key(f"blobs/{sha256[:2]}/{sha256}")
        resp = self._client.get_object(Bucket=self.bucket, Key=key)
        return resp["Body"].read()

    def put_artifact(self, rel_key: str, src_path: Path) -> str:
        key = self._key(f"artifacts/{rel_key.lstrip('/')}")
        self._client.upload_file(str(src_path), self.bucket, key)
        return f"s3://{self.bucket}/{key}"

    def get_artifact_path(self, artifact_uri: str) -> Path:
        prefix = f"s3://{self.bucket}/"
        key = artifact_uri[len(prefix):] if artifact_uri.startswith(prefix) else artifact_uri
        local = self.cache_dir / key
        local.parent.mkdir(parents=True, exist_ok=True)
        self._client.download_file(self.bucket, key, str(local))
        return local

    def materialize_snapshot(
        self,
        manifest: Manifest,
        dest_dir: Path,
        extra_files: dict[str, str] | None = None,
    ) -> list[Path]:
        dest = dest_dir.resolve()
        dest.mkdir(parents=True, exist_ok=True)
        file_map: dict[str, str] = {entry.path: entry.sha256 for entry in manifest.files}
        if extra_files:
            file_map.update(extra_files)
        written: list[Path] = []
        for rel_path, sha256 in sorted(file_map.items()):
            out_path = (dest / rel_path).resolve()
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_bytes(self.get_blob(sha256))
            written.append(out_path)
        return written


def get_object_store(storage_uri: str | None = None) -> ObjectStoreBackend:
    """根据 `STORAGE_URI` 环境变量或显式 URI 构建对应的 CAS / S3 存储后端。"""
    uri = storage_uri or get_settings().storage_uri
    if uri.startswith("s3://"):
        without_scheme = uri[5:]
        bucket, _, prefix = without_scheme.partition("/")
        if not bucket:
            raise ValueError(f"Invalid S3 storage URI: {uri}")
        return S3ObjectStoreBackend(bucket=bucket, prefix=prefix)
    return LocalCASBackend(root_dir=Path(uri))
