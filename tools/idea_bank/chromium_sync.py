"""Read Chromium Reading List records without opening or changing LevelDB."""
from pathlib import Path
from datetime import datetime, timezone
import hashlib
import struct


def varint(data, offset=0):
    number = 0
    for shift in range(0, 70, 7):
        if offset >= len(data):
            raise ValueError("Truncated varint")
        value = data[offset]
        offset += 1
        number |= (value & 127) << shift
        if value < 128:
            return number, offset
    raise ValueError("Oversized varint")


def blob(data, offset):
    length, offset = varint(data, offset)
    end = offset + length
    if end > len(data):
        raise ValueError("Truncated bytes")
    return data[offset:end], end


def _crc_table():
    table = []
    for value in range(256):
        for _ in range(8):
            value = (value >> 1) ^ (0x82F63B78 if value & 1 else 0)
        table.append(value)
    return table


_CRC_TABLE = _crc_table()


def masked_crc(data):
    value = 0xFFFFFFFF
    for byte in data:
        value = _CRC_TABLE[(value ^ byte) & 255] ^ (value >> 8)
    value ^= 0xFFFFFFFF
    return (((value >> 15) | (value << 17)) + 0xA282EAD8) & 0xFFFFFFFF


def logical_records(data):
    """Yield complete checksum-verified records; ignore incomplete final tails."""
    offset = 0
    fragments = None
    while offset < len(data):
        remaining = 32768 - offset % 32768
        if remaining < 7:
            if any(data[offset:min(len(data), offset + remaining)]):
                raise ValueError("Invalid log padding")
            offset += remaining
            continue
        if offset + 7 > len(data):
            return
        checksum, length, kind = struct.unpack_from("<IHB", data, offset)
        offset += 7
        if checksum == length == kind == 0:
            end = min(len(data), offset - 7 + remaining)
            if any(data[offset - 7:end]):
                raise ValueError("Invalid zero padding")
            offset = end
            continue
        if length > remaining - 7:
            raise ValueError("Physical record crosses a block")
        if offset + length > len(data):
            return
        payload = data[offset:offset + length]
        offset += length
        if masked_crc(bytes([kind]) + payload) != checksum:
            raise ValueError("Log checksum mismatch")
        if kind == 1:
            if fragments is not None:
                raise ValueError("Abandoned log fragment")
            yield payload
        elif kind == 2:
            if fragments is not None:
                raise ValueError("Nested log fragment")
            fragments = bytearray(payload)
        elif kind == 3:
            if fragments is None:
                raise ValueError("Orphan middle fragment")
            fragments += payload
        elif kind == 4:
            if fragments is None:
                raise ValueError("Orphan final fragment")
            fragments += payload
            yield bytes(fragments)
            fragments = None
        else:
            raise ValueError("Unknown physical record type")


def manifest_state(data):
    tables = {}
    log_number = previous_log_number = 0
    for edit in logical_records(data):
        offset = 0
        deleted = []
        added = []
        while offset < len(edit):
            tag, offset = varint(edit, offset)
            if tag == 1:
                _, offset = blob(edit, offset)
            elif tag in (2, 3, 4, 9):
                number, offset = varint(edit, offset)
                if tag == 2:
                    log_number = number
                elif tag == 9:
                    previous_log_number = number
            elif tag == 5:
                _, offset = varint(edit, offset)
                _, offset = blob(edit, offset)
            elif tag == 6:
                level, offset = varint(edit, offset)
                number, offset = varint(edit, offset)
                deleted.append((level, number))
            elif tag == 7:
                level, offset = varint(edit, offset)
                number, offset = varint(edit, offset)
                size, offset = varint(edit, offset)
                _, offset = blob(edit, offset)
                _, offset = blob(edit, offset)
                added.append(((level, number), size))
            else:
                raise ValueError("Unsupported manifest field")
        for key in deleted:
            tables.pop(key, None)
        tables.update(added)
    return tables, log_number, previous_log_number


def snappy(data):
    target, offset = varint(data)
    output = bytearray()
    if target > 128 * 1024 * 1024:
        raise ValueError("Oversized decompressed block")
    while offset < len(data):
        tag = data[offset]
        offset += 1
        kind = tag & 3
        if kind == 0:
            length = tag >> 2
            if length < 60:
                length += 1
            else:
                count = length - 59
                if offset + count > len(data):
                    raise ValueError("Truncated literal size")
                length = int.from_bytes(data[offset:offset + count], "little") + 1
                offset += count
            if offset + length > len(data):
                raise ValueError("Truncated literal")
            output += data[offset:offset + length]
            offset += length
        else:
            count = {1: 1, 2: 2, 3: 4}[kind]
            if offset + count > len(data):
                raise ValueError("Truncated copy")
            distance = int.from_bytes(data[offset:offset + count], "little")
            offset += count
            if kind == 1:
                length = ((tag >> 2) & 7) + 4
                distance |= (tag & 224) << 3
            else:
                length = (tag >> 2) + 1
            if not 0 < distance <= len(output):
                raise ValueError("Invalid copy distance")
            for _ in range(length):
                output.append(output[-distance])
        if len(output) > target:
            raise ValueError("Expanded past declared block size")
    if len(output) != target:
        raise ValueError("Incorrect decompressed block size")
    return bytes(output)


def block(data, offset, length):
    if offset < 0 or offset + length + 5 > len(data):
        raise ValueError("Block outside table")
    raw = data[offset:offset + length]
    kind = data[offset + length]
    checksum = int.from_bytes(data[offset + length + 1:offset + length + 5], "little")
    if masked_crc(raw + bytes([kind])) != checksum:
        raise ValueError("Table checksum mismatch")
    if kind == 0:
        return raw
    if kind == 1:
        return snappy(raw)
    raise ValueError("Unsupported table compression")


def entries(data):
    if len(data) < 4:
        raise ValueError("Short table block")
    restart_count = int.from_bytes(data[-4:], "little")
    stop = len(data) - 4 - restart_count * 4
    if restart_count < 1 or stop < 0:
        raise ValueError("Invalid restart count")
    offset = 0
    previous = b""
    while offset < stop:
        shared, offset = varint(data, offset)
        key_length, offset = varint(data, offset)
        value_length, offset = varint(data, offset)
        if shared > len(previous) or offset + key_length + value_length > stop:
            raise ValueError("Invalid table entry")
        key = previous[:shared] + data[offset:offset + key_length]
        offset += key_length
        value = data[offset:offset + value_length]
        offset += value_length
        yield key, value
        previous = key
    if offset != stop:
        raise ValueError("Invalid table block ending")


def table_entries(data):
    if len(data) < 48 or int.from_bytes(data[-8:], "little") != 0xDB4775248B80FB57:
        raise ValueError("Invalid table footer")
    offset = len(data) - 48
    _, offset = varint(data, offset)
    _, offset = varint(data, offset)
    index_offset, offset = varint(data, offset)
    index_length, offset = varint(data, offset)
    for _, handle in entries(block(data, index_offset, index_length)):
        data_offset, cursor = varint(handle)
        data_length, cursor = varint(handle, cursor)
        yield from entries(block(data, data_offset, data_length))


def write_batch(data):
    if len(data) < 12:
        raise ValueError("Short write batch")
    sequence, count = struct.unpack_from("<QI", data)
    offset = 12
    result = []
    for increment in range(count):
        if offset >= len(data):
            raise ValueError("Truncated write batch")
        kind = data[offset]
        offset += 1
        if kind not in (0, 1):
            raise ValueError("Invalid write type")
        key, offset = blob(data, offset)
        value = b""
        if kind == 1:
            value, offset = blob(data, offset)
        result.append((key, sequence + increment, kind, value))
    if offset != len(data):
        raise ValueError("Incorrect write batch count")
    return result


def capture(directory, attempts=4):
    """Capture a stable in-memory view; never open the live LevelDB engine."""
    directory = Path(directory).expanduser()

    def inventory():
        result = {}
        for path in directory.iterdir():
            if path.name == "CURRENT" or path.name.startswith("MANIFEST-") or path.suffix in (".ldb", ".sst", ".log"):
                stat = path.stat()
                result[path.name] = (stat.st_ino, stat.st_size, stat.st_mtime_ns)
        return result

    for _ in range(attempts):
        try:
            before = inventory()
            files = {name: (directory / name).read_bytes() for name in before}
            if before == inventory() and all(len(files[name]) == values[1] for name, values in before.items()):
                return files
        except FileNotFoundError:
            pass
    raise RuntimeError("Chrome Sync store changed during every capture; retry when quiet")


def current_records(files):
    manifest = files["CURRENT"].decode("ascii").strip()
    if not manifest.startswith("MANIFEST-") or "/" in manifest or "\\" in manifest:
        raise ValueError("Invalid CURRENT")
    tables, log_number, previous_log_number = manifest_state(files[manifest])
    records = {}

    def apply(key, sequence, kind, value):
        if kind not in (0, 1):
            raise ValueError("Invalid internal value type")
        prior = records.get(key)
        if prior is None or sequence > prior[0]:
            records[key] = sequence, kind, value
        elif sequence == prior[0] and (kind, value) != prior[1:]:
            raise ValueError("Inconsistent duplicate sequence")

    for (_, number), expected_size in tables.items():
        names = [name for name in (f"{number:06d}.ldb", f"{number:06d}.sst") if name in files]
        if len(names) != 1:
            raise ValueError("Missing or duplicate active table")
        data = files[names[0]]
        if len(data) != expected_size:
            raise ValueError("Active table size mismatch")
        for key, value in table_entries(data):
            if len(key) < 8:
                raise ValueError("Short internal key")
            trailer = int.from_bytes(key[-8:], "little")
            apply(key[:-8], trailer >> 8, trailer & 255, value)
    for name, data in sorted(files.items()):
        if not (name.endswith(".log") and name[:-4].isdigit()):
            continue
        number = int(name[:-4])
        if number >= log_number or number == previous_log_number:
            for batch in logical_records(data):
                for key, sequence, kind, value in write_batch(batch):
                    apply(key, sequence, kind, value)
    return records


def proto_fields(data):
    result = {}
    offset = 0
    while offset < len(data):
        tag, offset = varint(data, offset)
        field, wire = tag >> 3, tag & 7
        if field == 0:
            raise ValueError("Zero protobuf field")
        if wire == 0:
            value, offset = varint(data, offset)
        elif wire == 2:
            value, offset = blob(data, offset)
        elif wire in (1, 5):
            length = 8 if wire == 1 else 4
            if offset + length > len(data):
                raise ValueError("Truncated fixed protobuf field")
            value = data[offset:offset + length]
            offset += length
        else:
            raise ValueError("Unsupported protobuf wire type")
        result[field] = value
    return result


def reading_list(records):
    prefixes = (b"reading_list-dt-", b"A-reading_list-dt-")
    for key, (sequence, kind, value) in records.items():
        prefix = next((p for p in prefixes if key.startswith(p)), None)
        if prefix is None or kind == 0:
            continue
        fields = proto_fields(value)
        url = fields.get(3, fields.get(1, b"")).decode("utf8")
        entry_id = fields.get(1, b"").decode("utf8")
        if not url.startswith(("http://", "https://")) or (entry_id and entry_id != url) or key[len(prefix):].decode("utf8") != url:
            raise ValueError("Invalid ReadingListLocal URL identity")
        yield {
            "url": url,
            "entry_id": url,
            "title": fields.get(2, b"").decode("utf8"),
            "creation_time_us": fields.get(4),
            "update_time_us": fields.get(5),
            "reading_status": fields.get(6, 2),
            "source_sequence": sequence,
            "source_storage": "account" if prefix.startswith(b"A-") else "default",
        }


def load_reading_list(directory):
    return list(reading_list(current_records(capture(directory))))


def read_reading_list(directory):
    """Return (rows, audit report), with no raw personal URLs in the report."""
    directory = Path(directory).expanduser().resolve()
    files = capture(directory)
    observed_at = datetime.now(timezone.utc).isoformat()
    records = current_records(files)
    rows = sorted(reading_list(records), key=lambda row: row["url"])
    digests = {name: hashlib.sha256(data).hexdigest() for name, data in sorted(files.items())}
    aggregate = hashlib.sha256()
    for name, digest in digests.items():
        aggregate.update(name.encode("utf8") + b"\0" + digest.encode("ascii") + b"\n")
    report = {
        "observed_at": observed_at,
        "source_path": str(directory),
        "active_entry_count": len(rows),
        "default_entry_count": sum(row["source_storage"] == "default" for row in rows),
        "account_entry_count": sum(row["source_storage"] == "account" for row in rows),
        "latest_key_count": len(records),
        "active_key_count": sum(value[1] == 1 for value in records.values()),
        "capture_sha256": aggregate.hexdigest(),
        "capture_file_sha256": digests,
        "capture_method": "stable_in_memory_inventory; CURRENT/MANIFEST active tables; CRC32C verified; latest sequence; tombstones respected",
    }
    return rows, report


def self_test():
    url = b"https://example.org/essay"
    value = b"\x0a" + bytes([len(url)]) + url + b"\x12\x05Title" + b"\x1a" + bytes([len(url)]) + url
    key = b"reading_list-dt-" + url
    assert list(reading_list({key: (1, 1, value)}))[0]["title"] == "Title"
    assert list(reading_list({key: (1, 1, value)}))[0]["entry_id"] == url.decode()
    assert list(reading_list({key: (2, 0, b"")})) == []
    batch = struct.pack("<QI", 10, 2) + b"\x01" + bytes([len(key)]) + key + bytes([len(value)]) + value + b"\x00" + bytes([len(key)]) + key
    assert [record[2] for record in write_batch(batch)] == [1, 0]
    assert snappy(b"\x05\x00a\x01\x01") == b"aaaaa"
