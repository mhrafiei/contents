from pathlib import Path

# 10 MB in bytes (use 10 * 1000 * 1000 for decimal megabytes)
SIZE_LIMIT = 10 * 1024 * 1024

def find_large_files(directory: Path, limit: int) -> None:
    for item in directory.rglob("*"):
        # Skip directories and broken symlinks
        if item.is_file() and not item.is_symlink():
            try:
                file_size = item.stat().st_size
                if file_size > limit:
                    size_mb = file_size / (1024 * 1024)
                    full_path = item.resolve()
                    # Print both the standard full path and clickable file:// URL
                    print(f"[{size_mb:.2f} MB] {full_path}")
                    print(f"    URL: {full_path.as_uri()}\n")
            except OSError as e:
                # Handle permission errors or files deleted during scan
                print(f"Could not access {item}: {e}")

if __name__ == "__main__":
    current_dir = Path.cwd()
    print(f"Scanning '{current_dir}' for files larger than 10 MB...\n")
    find_large_files(current_dir, SIZE_LIMIT)