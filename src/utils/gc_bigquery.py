from __future__ import annotations

import io

import polars as pl

from google.cloud import bigquery


class GCBigquery:
    def __init__(self, json_credentials_path: str) -> None:
        self.client = bigquery.Client.from_service_account_json(json_credentials_path)

    def execute_query(
        self, query: str, params: list[bigquery.ScalarQueryParameter] | None = None
    ) -> pl.DataFrame:
        job_config = (
            bigquery.QueryJobConfig(query_parameters=params) if params else None
        )
        query_job = self.client.query(query, job_config=job_config)
        df = pl.from_arrow(query_job.result().to_arrow())
        if isinstance(df, pl.Series):
            df = df.to_frame()
        return df

    def update_with_dml(self, query: str) -> int:
        query_job = self.client.query(query)
        # Wait for query job to finish.
        query_job.result()

        affected_rows = query_job.num_dml_affected_rows
        if affected_rows is None:
            raise RuntimeError("DML query did not report the number of affected rows")

        print(f"DML query modified {affected_rows} rows.")
        return affected_rows

    def upload_dataframe(
        self,
        df: pl.DataFrame,
        project: str,
        destination: str,
        data_format: str,
        mode: str,
        schema: list[bigquery.SchemaField] | None = None,
        use_legacy: bool = True,
        partition_field: str | None = None,
        cluster_fields: list[str] | None = None,
    ) -> None:
        print("Uploading dataframe to BigQuery...")
        print(df)
        write_dispositions = {
            "append": bigquery.WriteDisposition.WRITE_APPEND,
            "overwrite": bigquery.WriteDisposition.WRITE_TRUNCATE,
        }
        write_disposition = write_dispositions.get(
            mode, bigquery.WriteDisposition.WRITE_EMPTY
        )

        with io.BytesIO() as stream:
            if data_format == "parquet":
                df.write_parquet(stream)
            elif data_format == "csv":
                df.write_csv(stream)
            elif data_format == "json":
                df.write_ndjson(stream)
            else:
                raise ValueError(f"Unsupported format: {data_format}")

            stream.seek(0)
            # Configure job
            job_config = bigquery.LoadJobConfig(
                write_disposition=write_disposition, autodetect=not schema
            )

            if use_legacy:
                job_config.source_format = data_format.upper()
            else:
                job_config.source_format = bigquery.SourceFormat.NEWLINE_DELIMITED_JSON

            if schema:
                job_config.schema = schema

            # Add partitioning if specified
            if partition_field:
                job_config.time_partitioning = bigquery.TimePartitioning(
                    field=partition_field,
                )

            # Add clustering if specified (BigQuery allows up to 4 clustering fields)
            if cluster_fields:
                job_config.clustering_fields = cluster_fields[:4]

            # Execute upload job
            job = self.client.load_table_from_file(
                stream,
                destination=destination,
                project=project,
                job_config=job_config,
            )

            job.result()  # Waits for the job to complete
