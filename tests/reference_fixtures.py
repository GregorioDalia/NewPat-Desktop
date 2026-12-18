"""Small BGZF fixtures with a real gzip payload and block length."""
import struct
import zlib


def bgzf_block(data):
    payload = zlib.compress(data)[2:-4]
    size = 18 + len(payload) + 8
    return (b"\x1f\x8b\x08\x04" + bytes(6) + b"\x06\x00BC\x02\x00" + struct.pack("<H", size - 1)
            + payload + struct.pack("<II", zlib.crc32(data), len(data)))
