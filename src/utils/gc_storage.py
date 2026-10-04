from __future__ import annotations

import datetime as dt
import io
import json
import mimetypes
import pathlib

from typing import TYPE_CHECKING, Any, Literal

import pandas as pd
import yaml

from google.api_core.exceptions import GoogleAPIError
from google.cloud import storage
from google.cloud.exceptions import Conflict, ServerError
from google.cloud.storage import transfer_manager
from google.cloud.storage.retry import DEFAULT_RETRY
from tenacity import retry, stop_after_attempt, wait_exponential
from tqdm import tqdm


if TYPE_CHECKING:
    from collections.abc import Iterable


STORAGE_CLASSES = ("STANDARD", "NEARLINE", "COLDLINE", "ARCHIVE")


def _encode_payload(data: Any, data_format: str) -> Any:
    """Serialize upload data for the requested format."""
    if data_format == "parquet":
        if isinstance(data, dict):
            frame = pd.DataFrame([data])
        elif isinstance(data, list):
            frame = pd.DataFrame(data)
        else:
            raise TypeError(f"Invalid data type for parquet format: {type(data)}")
        return frame.to_parquet()
    if data_format == "json":
        return json.dumps(data, ensure_ascii=False)
    return data


def _blob_destination(
    prefix: str | None,
    file_name: str,
    data_format: str,
    add_date_folder: bool,
) -> str:
    """Blob path for an upload, optionally under a UTC date folder."""
    base = pathlib.Path(prefix) if prefix is not None else None
    if add_date_folder:
        date_folder = dt.datetime.now(dt.UTC).strftime("%Y-%m-%d")
        base = (base or pathlib.Path()).joinpath(date_folder)
    if base is not None:
        return f"{base.joinpath(file_name)}.{data_format}"
    return f"{pathlib.Path(file_name)}.{data_format}"


class GCStorageError(Exception):
    pass


class GCStorage:
    def __init__(self, json_credentials_path: str = "") -> None:
        self.client = storage.Client.from_service_account_json(json_credentials_path)

    def create_bucket(
        self,
        bucket_name: str,
        storage_class: str = STORAGE_CLASSES[0],
        bucket_location: str = "ASIA-SOUTHEAST1",
    ) -> storage.Bucket | None:
        bucket = self.client.bucket(bucket_name)
        bucket.storage_class = storage_class
        bucket.iam_configuration.uniform_bucket_level_access_enabled = True
        bucket.iam_configuration.public_access_prevention = "enforced"
        try:
            return self.client.create_bucket(bucket, location=bucket_location)
        except Conflict:
            print(f"Conflict: [Warning] >>> Bucket already exists: {bucket_name}")
            return None

    def get_bucket(self, bucket_name: str) -> storage.Bucket:
        return self.client.get_bucket(bucket_name)

    def list_buckets(self) -> list[str]:
        buckets = self.client.list_buckets()

        return [bucket.name for bucket in buckets]

    def upload_file(
        self,
        bucket_or_name: storage.Bucket | str,
        blob_destination: str,
        file_path: str,
        file_format: str,
    ) -> None:
        if isinstance(bucket_or_name, str):
            bucket = self.get_bucket(bucket_or_name)
        else:
            bucket = bucket_or_name
        blob = bucket.blob(blob_destination, chunk_size=1024 * 1024 * 4)

        if file_format == "json":
            content_type = "application/json"
        elif file_format == "parquet":
            content_type = "application/octet-stream"
        else:
            content_type = (
                mimetypes.guess_type(file_path)[0] or "application/octet-stream"
            )

        blob.upload_from_filename(file_path, content_type=content_type, timeout=600)

    @retry(
        stop=stop_after_attempt(5), wait=wait_exponential(multiplier=1, min=1, max=10)
    )
    def upload_many_blobs_with_transfer_manager(
        self,
        bucket_name: str,
        prefix: str,
        filenames: list[str],
        source_directory: str = "",
        workers: int = 8,
        worker_type: Literal["process", "thread"] = transfer_manager.PROCESS,
    ) -> None:
        """Upload every file in a list to a bucket, concurrently in a process pool.

        Each blob name is derived from the filename, not including the
        `source_directory` parameter. For complete control of the blob name for each
        file (and other aspects of individual blob metadata), use
        transfer_manager.upload_many() instead.
        """
        bucket = self.client.bucket(bucket_name)
        if prefix[-1] != "/":
            prefix += "/"

        # Initialize tqdm progress bar
        with tqdm(total=len(filenames), desc="Uploading files", unit="file") as pbar:
            results = transfer_manager.upload_many_from_filenames(
                bucket,
                filenames,
                blob_name_prefix=prefix,
                source_directory=source_directory,
                max_workers=workers,
                upload_kwargs={"timeout": 600, "retry": DEFAULT_RETRY},
                worker_type=worker_type,
            )

            # Update progress bar as files are uploaded
            for name, result in zip(filenames, results, strict=False):
                if isinstance(result, Exception):
                    print(f"Failed to upload {name} due to exception: {result}")
                else:
                    pbar.update(
                        1
                    )  # Increment the progress bar for each successful upload

        print(
            f"Uploaded {len(filenames)}/{len(results)} to bucket `{bucket.name}` "
            f"at prefix `{prefix}`."
        )

    def upload_data(
        self,
        bucket: storage.Bucket,
        prefix: str | None,
        file_name: str,
        data: Any,
        data_format: str = "json",
        add_date_folder: bool = False,
    ) -> str | None:
        if data_format not in ("json", "parquet", "jpg"):
            raise ValueError(f"Unsupported format: {data_format}")

        payload = _encode_payload(data, data_format)
        blob = bucket.blob(
            _blob_destination(prefix, file_name, data_format, add_date_folder)
        )

        try:
            if data_format == "json":
                blob.upload_from_string(payload, "application/json", timeout=6000)
            elif data_format == "parquet":
                blob.upload_from_string(payload, "application/octet-stream")
            else:
                blob.upload_from_string(payload, content_type="image/jpg")
                return blob.public_url
        except ServerError as e:
            print(f"Server error when uploading file {file_name}: {e}")
            return None
        return None

    def list_blobs(self, bucket: storage.Bucket) -> Iterable[storage.Blob]:
        return self.client.list_blobs(bucket)

    def get_latest_folder(self, bucket: storage.Bucket, prefix: str) -> str | None:
        blobs = bucket.list_blobs(prefix=prefix)
        sub_folders: list[str] = []
        for blob in blobs:
            sub_folder = blob.name.split("/")[-2]
            if sub_folder in sub_folders:
                continue
            try:
                dt.date.fromisoformat(sub_folder)
            except ValueError:
                continue
            sub_folders.append(sub_folder)
        if sub_folders:
            sub_folders.sort(reverse=False)
            return sub_folders[-1]
        print(f"Do not have latest folder in: {prefix}")
        return None

    def get_file(
        self,
        bucket: storage.Bucket | str,
        prefix: str,
        file_name: str,
        file_format: str = "json",
        download_as: str = "s",
    ) -> Any:
        """Download a file from a Google Cloud Storage bucket.

        Parameters:
            bucket: The bucket (or its name).
            prefix: The path to the file within the bucket.
            file_name: The file name.
            file_format: `json` or `yaml` when downloading as a string.
            download_as: `s` for a parsed string, anything else for raw bytes.

        Returns:
            The parsed content, the raw bytes, or None on a GCS error.
        """
        if isinstance(bucket, str):
            bucket = self.client.get_bucket(bucket)
        if download_as == "s" and file_format not in ("json", "yaml"):
            raise ValueError(f"Unsupported format: {file_format}")

        blob_name = f"{pathlib.Path(prefix).joinpath(file_name)}"
        try:
            blob = bucket.blob(blob_name)
            if download_as == "s":
                raw = blob.download_as_string().decode("utf-8")
                data: Any = (
                    json.loads(raw) if file_format == "json" else yaml.safe_load(raw)
                )
            else:
                data = blob.download_as_bytes()
        except GoogleAPIError as e:
            print(f"Error at get_file: {e}")
            return None
        return data

    def fetch_data(
        self,
        bucket: storage.Bucket | str,
        prefix: str,
        data_format: str,
        return_type: str = "dataframe",
    ) -> Any:
        if isinstance(bucket, str):
            bucket = self.client.get_bucket(bucket)
        blobs = bucket.list_blobs(prefix=prefix)

        datas: list[Any] = []
        for blob in blobs:
            if blob.name in prefix or blob.name[:-1] in prefix:
                continue
            if data_format == "json":
                # first way
                data = blob.download_as_string()
                if return_type == "dataframe":
                    datas.append(pd.DataFrame(json.loads(data)))
                else:
                    datas.append(json.loads(data))
            elif data_format == "parquet":
                data = blob.download_as_bytes()
                pq_data = io.BytesIO(data)
                datas.append(pd.read_parquet(pq_data))

        if return_type == "dataframe":
            return pd.concat(datas)
        if len(datas) == 1:
            return datas[0]
        return datas
