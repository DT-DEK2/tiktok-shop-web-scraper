import asyncio
import json
import os
import tempfile
import time

import pytest
import yaml

from src.utils.file_util import FileFormat, aread_file, asave_file, read_file, save_file


NUM_FILES = 500


@pytest.fixture
def temp_dir():
    """Create a temporary directory for test files."""
    with tempfile.TemporaryDirectory() as tmpdir:
        yield tmpdir


class TestAsyncFileOperations:
    """Test class for async file operations (aread_file and asave_file)."""

    @pytest.mark.asyncio
    async def test_asave_file_json(self, temp_dir):
        """Test saving JSON data asynchronously."""
        data = {"name": "test", "value": 123, "nested": {"key": "val"}}
        path = os.path.join(temp_dir, "test.json")

        await asave_file(data, path, FileFormat.JSON)

        assert os.path.exists(path)
        with open(path, encoding="utf-8") as f:
            loaded_data = json.load(f)
        assert loaded_data == data

    @pytest.mark.asyncio
    async def test_aread_file_json(self, temp_dir):
        """Test reading JSON data asynchronously."""
        data = {"name": "test", "value": 123, "nested": {"key": "val"}}
        path = os.path.join(temp_dir, "test.json")

        # Create the JSON file first
        with open(path, "w", encoding="utf-8") as f:
            json.dump(data, f)

        result = await aread_file(path, FileFormat.JSON)

        assert result == data

    @pytest.mark.asyncio
    async def test_asave_file_html(self, temp_dir):
        """Test saving HTML data asynchronously."""
        html_data = "<html><body><h1>Test</h1></body></html>"
        path = os.path.join(temp_dir, "test.html")

        await asave_file(html_data, path, FileFormat.HTML)

        assert os.path.exists(path)
        with open(path) as f:
            content = f.read()
        assert content == html_data

    @pytest.mark.asyncio
    async def test_aread_file_html(self, temp_dir):
        """Test reading HTML data asynchronously."""
        html_data = "<html><body><h1>Test</h1></body></html>"
        path = os.path.join(temp_dir, "test.html")

        # Create the HTML file first
        with open(path, "w") as f:
            f.write(html_data)

        result = await aread_file(path, FileFormat.HTML)

        assert result.h1.text == "Test"

    @pytest.mark.asyncio
    async def test_asave_file_txt(self, temp_dir):
        """Test saving TXT data asynchronously."""
        txt_data = "Line 1\nLine 2\nLine 3"
        path = os.path.join(temp_dir, "test.txt")

        await asave_file(txt_data, path, FileFormat.TXT)

        assert os.path.exists(path)
        with open(path, encoding="utf-8") as f:
            content = f.read()
        assert content == txt_data

    @pytest.mark.asyncio
    async def test_aread_file_csv(self, temp_dir):
        """Test reading CSV data asynchronously."""
        csv_data = "name,value\ntest1,100\ntest2,200"
        path = os.path.join(temp_dir, "test.csv")

        # Create the CSV file first
        with open(path, "w") as f:
            f.write(csv_data)

        result = await aread_file(path, FileFormat.CSV)

        assert len(result) == 2
        assert result[0]["name"] == "test1"
        assert result[1]["name"] == "test2"

    @pytest.mark.asyncio
    async def test_aread_file_yaml(self, temp_dir):
        """Test reading YAML data asynchronously."""
        yaml_data = {"name": "test", "value": 123, "list": [1, 2, 3]}
        path = os.path.join(temp_dir, "test.yaml")

        # Create the YAML file first
        with open(path, "w") as f:
            yaml.dump(yaml_data, f)

        result = await aread_file(path, FileFormat.YAML)

        assert result == yaml_data

    @pytest.mark.asyncio
    async def test_aread_file_txt_with_custom_delimiter(self, temp_dir):
        """Test reading TXT (TSV) data with custom delimiter asynchronously."""
        tsv_data = "name\tvalue\ntest1\t100\ntest2\t200"
        path = os.path.join(temp_dir, "test.txt")

        # Create the TSV file first
        with open(path, "w") as f:
            f.write(tsv_data)

        result = await aread_file(path, FileFormat.TXT, delimiter="\t")

        assert len(result) == 2
        assert result[0]["name"] == "test1"
        assert result[0]["value"] == "100"

    @pytest.mark.asyncio
    async def test_aread_file_unsupported_format(self, temp_dir):
        """Test reading with unsupported format raises ValueError."""
        path = os.path.join(temp_dir, "test.xyz")

        with pytest.raises(ValueError, match="Unsupported file format"):
            await aread_file(path, "xyz")  # type: ignore

    @pytest.mark.asyncio
    async def test_asave_file_unsupported_format(self, temp_dir):
        """Test saving with unsupported format raises ValueError."""
        path = os.path.join(temp_dir, "test.xyz")

        with pytest.raises(ValueError, match="Unsupported file format"):
            await asave_file("data", path, "xyz")  # type: ignore

    @pytest.mark.asyncio
    async def test_aread_file_not_found(self, temp_dir):
        """Test reading non-existent file raises FileNotFoundError."""
        path = os.path.join(temp_dir, "nonexistent.json")

        with pytest.raises(FileNotFoundError):
            await aread_file(path, FileFormat.JSON)

    @pytest.mark.asyncio
    async def test_roundtrip_json(self, temp_dir):
        """Test save and read back JSON data."""
        original_data = {
            "users": [
                {"id": 1, "name": "Alice"},
                {"id": 2, "name": "Bob"},
            ],
            "count": 2,
        }
        path = os.path.join(temp_dir, "roundtrip.json")

        await asave_file(original_data, path, FileFormat.JSON)
        result = await aread_file(path, FileFormat.JSON)

        assert result == original_data

    @pytest.mark.asyncio
    async def test_roundtrip_csv(self, temp_dir):
        """Test save and read back CSV data."""
        # Create CSV manually since asave_file doesn't support CSV format
        csv_content = "id,name,age\n1,Alice,30\n2,Bob,25"
        path = os.path.join(temp_dir, "roundtrip.csv")

        with open(path, "w") as f:
            f.write(csv_content)

        result = await aread_file(path, FileFormat.CSV)

        assert len(result) == 2
        assert result[0]["name"] == "Alice"
        assert result[1]["name"] == "Bob"


# Alternative tests without pytest-asyncio (using asyncio.run)
class TestAsyncFileOperationsWithoutAsyncio:
    """Alternative test class using asyncio.run() instead of pytest-asyncio."""

    @staticmethod
    def test_asave_file_json_without_asyncio_marker():
        """Test saving JSON data without pytest-asyncio."""
        data = {"test": "data", "value": 42}
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "test.json")

            asyncio.run(asave_file(data, path, FileFormat.JSON))

            assert os.path.exists(path)
            with open(path, encoding="utf-8") as f:
                loaded_data = json.load(f)
            assert loaded_data == data

    @staticmethod
    def test_aread_file_json_without_asyncio_marker():
        """Test reading JSON data without pytest-asyncio."""
        data = {"test": "data", "value": 42}
        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "test.json")

            # Create the JSON file first
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f)

            result = asyncio.run(aread_file(path, FileFormat.JSON))

            assert result == data


class TestBenchmarkAsyncFileOperations:
    """Benchmark tests for async file operations with multiple files."""

    @pytest.mark.asyncio
    async def test_benchmark_asave_multiple_files_json(self, temp_dir):
        """Benchmark saving multiple JSON files asynchronously."""
        num_files = NUM_FILES
        data = {"name": "test", "value": 123, "nested": {"key": "val"}}
        paths = [
            os.path.join(temp_dir, f"benchmark_{i}.json") for i in range(num_files)
        ]

        start_time = time.perf_counter()
        await asyncio.gather(
            *[asave_file(data, path, FileFormat.JSON) for path in paths]
        )
        end_time = time.perf_counter()

        elapsed = end_time - start_time
        print(
            f"\n[SAVE JSON] {num_files} files in {elapsed:.4f}s ({num_files / elapsed:.2f} files/sec)"
        )

        # Verify all files were created
        assert all(os.path.exists(path) for path in paths)

    @pytest.mark.asyncio
    async def test_benchmark_aread_multiple_files_json(self, temp_dir):
        """Benchmark reading multiple JSON files asynchronously."""
        num_files = NUM_FILES
        data = {"name": "test", "value": 123, "nested": {"key": "val"}}
        paths = [
            os.path.join(temp_dir, f"benchmark_{i}.json") for i in range(num_files)
        ]

        # Create all files first
        for path in paths:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f)

        start_time = time.perf_counter()
        results = await asyncio.gather(
            *[aread_file(path, FileFormat.JSON) for path in paths]
        )
        end_time = time.perf_counter()

        elapsed = end_time - start_time
        print(
            f"\n[READ JSON] {num_files} files in {elapsed:.4f}s ({num_files / elapsed:.2f} files/sec)"
        )

        # Verify all data was read correctly
        assert all(result == data for result in results)

    @pytest.mark.asyncio
    async def test_benchmark_asave_multiple_files_html(self, temp_dir):
        """Benchmark saving multiple HTML files asynchronously."""
        num_files = NUM_FILES
        html_data = "<html><body><h1>Test</h1></body></html>"
        paths = [
            os.path.join(temp_dir, f"benchmark_{i}.html") for i in range(num_files)
        ]

        start_time = time.perf_counter()
        await asyncio.gather(
            *[asave_file(html_data, path, FileFormat.HTML) for path in paths]
        )
        end_time = time.perf_counter()

        elapsed = end_time - start_time
        print(
            f"\n[SAVE HTML] {num_files} files in {elapsed:.4f}s ({num_files / elapsed:.2f} files/sec)"
        )

        assert all(os.path.exists(path) for path in paths)

    @pytest.mark.asyncio
    async def test_benchmark_aread_multiple_files_html(self, temp_dir):
        """Benchmark reading multiple HTML files asynchronously."""
        num_files = NUM_FILES
        html_data = "<html><body><h1>Test</h1></body></html>"
        paths = [
            os.path.join(temp_dir, f"benchmark_{i}.html") for i in range(num_files)
        ]

        # Create all files first
        for path in paths:
            with open(path, "w") as f:
                f.write(html_data)

        start_time = time.perf_counter()
        results = await asyncio.gather(
            *[aread_file(path, FileFormat.HTML) for path in paths]
        )
        end_time = time.perf_counter()

        elapsed = end_time - start_time
        print(
            f"\n[READ HTML] {num_files} files in {elapsed:.4f}s ({num_files / elapsed:.2f} files/sec)"
        )

        assert all(result.h1.text == "Test" for result in results)

    @pytest.mark.asyncio
    async def test_benchmark_aread_multiple_files_csv(self, temp_dir):
        """Benchmark reading multiple CSV files asynchronously."""
        num_files = NUM_FILES
        csv_data = "name,value\ntest1,100\ntest2,200"
        paths = [os.path.join(temp_dir, f"benchmark_{i}.csv") for i in range(num_files)]

        # Create all files first
        for path in paths:
            with open(path, "w") as f:
                f.write(csv_data)

        start_time = time.perf_counter()
        results = await asyncio.gather(
            *[aread_file(path, FileFormat.CSV) for path in paths]
        )
        end_time = time.perf_counter()

        elapsed = end_time - start_time
        print(
            f"\n[READ CSV] {num_files} files in {elapsed:.4f}s ({num_files / elapsed:.2f} files/sec)"
        )

        assert all(len(result) == 2 for result in results)

    @pytest.mark.asyncio
    async def test_benchmark_aread_multiple_files_yaml(self, temp_dir):
        """Benchmark reading multiple YAML files asynchronously."""
        num_files = NUM_FILES
        yaml_data = {"name": "test", "value": 123}
        paths = [
            os.path.join(temp_dir, f"benchmark_{i}.yaml") for i in range(num_files)
        ]

        # Create all files first
        for path in paths:
            with open(path, "w") as f:
                yaml.dump(yaml_data, f)

        start_time = time.perf_counter()
        results = await asyncio.gather(
            *[aread_file(path, FileFormat.YAML) for path in paths]
        )
        end_time = time.perf_counter()

        elapsed = end_time - start_time
        print(
            f"\n[READ YAML] {num_files} files in {elapsed:.4f}s ({num_files / elapsed:.2f} files/sec)"
        )

        assert all(result == yaml_data for result in results)

    @pytest.mark.asyncio
    async def test_benchmark_mixed_operations(self, temp_dir):
        """Benchmark mixed read and save operations asynchronously."""
        num_files = 30
        json_data = {"key": "value"}
        html_data = "<html><body>Test</body></html>"
        csv_data = "a,b\n1,2"
        yaml_data = {"x": 1}

        # Create paths for different formats
        json_paths = [
            os.path.join(temp_dir, f"json_{i}.json") for i in range(num_files)
        ]
        html_paths = [
            os.path.join(temp_dir, f"html_{i}.html") for i in range(num_files)
        ]
        csv_paths = [os.path.join(temp_dir, f"csv_{i}.csv") for i in range(num_files)]
        yaml_paths = [
            os.path.join(temp_dir, f"yaml_{i}.yaml") for i in range(num_files)
        ]

        # Create existing CSV and YAML files for reading
        for path in csv_paths:
            with open(path, "w") as f:
                f.write(csv_data)
        for path in yaml_paths:
            with open(path, "w") as f:
                yaml.dump(yaml_data, f)

        # Mix of save and read operations
        async def mixed_operations():
            save_tasks = [
                *[asave_file(json_data, p, FileFormat.JSON) for p in json_paths],
                *[asave_file(html_data, p, FileFormat.HTML) for p in html_paths],
            ]
            read_tasks = [
                *[aread_file(p, FileFormat.CSV) for p in csv_paths],
                *[aread_file(p, FileFormat.YAML) for p in yaml_paths],
            ]
            await asyncio.gather(*save_tasks, *read_tasks)

        start_time = time.perf_counter()
        await mixed_operations()
        end_time = time.perf_counter()

        elapsed = end_time - start_time
        total_ops = num_files * 4
        print(
            f"\n[MIXED] {total_ops} operations in {elapsed:.4f}s ({total_ops / elapsed:.2f} ops/sec)"
        )

    @pytest.mark.asyncio
    async def test_benchmark_large_data_json(self, temp_dir):
        """Benchmark saving large JSON data to multiple files."""
        num_files = 20
        # Create larger JSON data
        large_data = {
            "users": [
                {"id": i, "name": f"User{i}", "email": f"user{i}@example.com"}
                for i in range(1000)
            ]
        }
        paths = [os.path.join(temp_dir, f"large_{i}.json") for i in range(num_files)]

        start_time = time.perf_counter()
        await asyncio.gather(
            *[asave_file(large_data, path, FileFormat.JSON) for path in paths]
        )
        end_time = time.perf_counter()

        elapsed = end_time - start_time
        total_size = sum(os.path.getsize(path) for path in paths) / (1024 * 1024)
        print(
            f"\n[LARGE JSON] {num_files} files ({total_size:.2f} MB) in {elapsed:.4f}s ({num_files / elapsed:.2f} files/sec)"
        )

        assert all(os.path.exists(path) for path in paths)


class TestBenchmarkSyncFileOperations:
    """Benchmark tests for synchronous file operations with multiple files."""

    def test_benchmark_save_multiple_files_json(self, temp_dir):
        """Benchmark saving multiple JSON files synchronously."""
        num_files = NUM_FILES
        data = {"name": "test", "value": 123, "nested": {"key": "val"}}
        paths = [os.path.join(temp_dir, f"sync_{i}.json") for i in range(num_files)]

        start_time = time.perf_counter()
        for path in paths:
            save_file(data, path, FileFormat.JSON)
        end_time = time.perf_counter()

        elapsed = end_time - start_time
        print(
            f"\n[SYNC SAVE JSON] {num_files} files in {elapsed:.4f}s ({num_files / elapsed:.2f} files/sec)"
        )

        assert all(os.path.exists(path) for path in paths)

    def test_benchmark_read_multiple_files_json(self, temp_dir):
        """Benchmark reading multiple JSON files synchronously."""
        num_files = NUM_FILES
        data = {"name": "test", "value": 123, "nested": {"key": "val"}}
        paths = [os.path.join(temp_dir, f"sync_{i}.json") for i in range(num_files)]

        # Create all files first
        for path in paths:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(data, f)

        start_time = time.perf_counter()
        results = [read_file(path, FileFormat.JSON) for path in paths]
        end_time = time.perf_counter()

        elapsed = end_time - start_time
        print(
            f"\n[SYNC READ JSON] {num_files} files in {elapsed:.4f}s ({num_files / elapsed:.2f} files/sec)"
        )

        assert all(result == data for result in results)

    def test_benchmark_save_multiple_files_html(self, temp_dir):
        """Benchmark saving multiple HTML files synchronously."""
        num_files = NUM_FILES
        html_data = "<html><body><h1>Test</h1></body></html>"
        paths = [os.path.join(temp_dir, f"sync_{i}.html") for i in range(num_files)]

        start_time = time.perf_counter()
        for path in paths:
            save_file(html_data, path, FileFormat.HTML)
        end_time = time.perf_counter()

        elapsed = end_time - start_time
        print(
            f"\n[SYNC SAVE HTML] {num_files} files in {elapsed:.4f}s ({num_files / elapsed:.2f} files/sec)"
        )

        assert all(os.path.exists(path) for path in paths)

    def test_benchmark_read_multiple_files_html(self, temp_dir):
        """Benchmark reading multiple HTML files synchronously."""
        num_files = NUM_FILES
        html_data = "<html><body><h1>Test</h1></body></html>"
        paths = [os.path.join(temp_dir, f"sync_{i}.html") for i in range(num_files)]

        # Create all files first
        for path in paths:
            with open(path, "w") as f:
                f.write(html_data)

        start_time = time.perf_counter()
        results = [read_file(path, FileFormat.HTML) for path in paths]
        end_time = time.perf_counter()

        elapsed = end_time - start_time
        print(
            f"\n[SYNC READ HTML] {num_files} files in {elapsed:.4f}s ({num_files / elapsed:.2f} files/sec)"
        )

        assert all(result.h1.text == "Test" for result in results)

    def test_benchmark_read_multiple_files_csv(self, temp_dir):
        """Benchmark reading multiple CSV files synchronously."""
        num_files = NUM_FILES
        csv_data = "name,value\ntest1,100\ntest2,200"
        paths = [os.path.join(temp_dir, f"sync_{i}.csv") for i in range(num_files)]

        # Create all files first
        for path in paths:
            with open(path, "w") as f:
                f.write(csv_data)

        start_time = time.perf_counter()
        results = [read_file(path, FileFormat.CSV) for path in paths]
        end_time = time.perf_counter()

        elapsed = end_time - start_time
        print(
            f"\n[SYNC READ CSV] {num_files} files in {elapsed:.4f}s ({num_files / elapsed:.2f} files/sec)"
        )

        assert all(len(result) == 2 for result in results)

    def test_benchmark_read_multiple_files_yaml(self, temp_dir):
        """Benchmark reading multiple YAML files synchronously."""
        num_files = NUM_FILES
        yaml_data = {"name": "test", "value": 123}
        paths = [os.path.join(temp_dir, f"sync_{i}.yaml") for i in range(num_files)]

        # Create all files first
        for path in paths:
            with open(path, "w") as f:
                yaml.dump(yaml_data, f)

        start_time = time.perf_counter()
        results = [read_file(path, FileFormat.YAML) for path in paths]
        end_time = time.perf_counter()

        elapsed = end_time - start_time
        print(
            f"\n[SYNC READ YAML] {num_files} files in {elapsed:.4f}s ({num_files / elapsed:.2f} files/sec)"
        )

        assert all(result == yaml_data for result in results)

    def test_benchmark_save_large_data_json(self, temp_dir):
        """Benchmark saving large JSON data to multiple files synchronously."""
        num_files = 20
        large_data = {
            "users": [
                {"id": i, "name": f"User{i}", "email": f"user{i}@example.com"}
                for i in range(1000)
            ]
        }
        paths = [
            os.path.join(temp_dir, f"sync_large_{i}.json") for i in range(num_files)
        ]

        start_time = time.perf_counter()
        for path in paths:
            save_file(large_data, path, FileFormat.JSON)
        end_time = time.perf_counter()

        elapsed = end_time - start_time
        total_size = sum(os.path.getsize(path) for path in paths) / (1024 * 1024)
        print(
            f"\n[SYNC LARGE JSON] {num_files} files ({total_size:.2f} MB) in {elapsed:.4f}s ({num_files / elapsed:.2f} files/sec)"
        )

        assert all(os.path.exists(path) for path in paths)
        assert all(os.path.exists(path) for path in paths)
