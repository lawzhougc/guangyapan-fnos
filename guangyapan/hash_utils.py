import hashlib
import os
from typing import Optional, Callable, Dict, Any


def _read_exact(f, n: int) -> bytes:
    """Read up to n bytes from stream f, looping on short reads until n bytes or EOF."""
    buf = bytearray()
    while len(buf) < n:
        chunk = f.read(n - len(buf))
        if not chunk:
            break
        buf.extend(chunk)
    return bytes(buf)


def _get_gcid_block_size(file_size: int) -> int:
    if file_size <= 0x8000000:       # <= 128MB
        return 262144                # 256KB
    elif file_size <= 0x10000000:    # <= 256MB
        return 524288                # 512KB
    elif file_size <= 0x20000000:    # <= 512MB
        return 1048576               # 1MB
    else:
        return 2097152               # 2MB


def _get_cid_ranges(file_size: int):
    if file_size < 61440:
        return [(0, file_size)]
    mid = file_size // 3
    return [
        (0, 20480),
        (mid, mid + 20480),
        (file_size - 20480, file_size)
    ]


def calculate_all_hashes(
    file_path: str,
    cancel_event=None,
    progress_callback: Optional[Callable[[int, int], None]] = None
) -> Dict[str, Any]:
    """
    Single-pass calculation of MD5, GCID, and CID for Guangyapan upload.
    Cuts disk I/O by 50% compared to separate MD5 + GCID passes, guards against
    short reads on network mounts, and supports instant cancellation.
    """
    file_size = os.path.getsize(file_path)
    block_size = _get_gcid_block_size(file_size)
    cid_ranges = _get_cid_ranges(file_size)

    md5_hasher = hashlib.md5()
    gcid_hasher = hashlib.sha1()
    cid_hasher = hashlib.sha1()

    with open(file_path, "rb") as f:
        offset = 0
        last_cb_offset = 0
        while offset < file_size:
            if cancel_event is not None and cancel_event.is_set():
                raise InterruptedError("上传任务已取消")

            chunk_len = min(block_size, file_size - offset)
            chunk = _read_exact(f, chunk_len)
            if not chunk:
                break

            md5_hasher.update(chunk)
            gcid_hasher.update(hashlib.sha1(chunk).digest())

            chunk_end = offset + len(chunk)
            for r_start, r_end in cid_ranges:
                overlap_start = max(offset, r_start)
                overlap_end = min(chunk_end, r_end)
                if overlap_start < overlap_end:
                    cid_hasher.update(chunk[overlap_start - offset : overlap_end - offset])

            offset = chunk_end
            if progress_callback and (offset - last_cb_offset >= 16 * 1024 * 1024 or offset == file_size):
                last_cb_offset = offset
                progress_callback(offset, file_size)

    return {
        "md5": md5_hasher.hexdigest(),
        "gcid": gcid_hasher.hexdigest().upper(),
        "cid": cid_hasher.hexdigest().upper(),
        "fileSize": file_size
    }


def calculate_gcid_cid(file_path: str) -> Dict[str, Any]:
    """
    Calculate Xunlei/Guangyapan GCID and CID for a given file.
    """
    res = calculate_all_hashes(file_path)
    return {
        "gcid": res["gcid"],
        "cid": res["cid"],
        "fileSize": res["fileSize"]
    }


def calculate_file_md5(file_path: str) -> str:
    hasher = hashlib.md5()
    with open(file_path, "rb") as f:
        while True:
            chunk = f.read(1048576)  # 1MB
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()
