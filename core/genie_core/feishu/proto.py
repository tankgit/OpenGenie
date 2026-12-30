"""The long connection's frame (Feishu's `pbbp2.Frame`, protobuf) — just enough of protobuf to read and write it.

    message Header { string key = 1; string value = 2; }
    message Frame  { uint64 SeqID = 1; uint64 LogID = 2; int32 service = 3; int32 method = 4;
                     repeated Header headers = 5; string payload_encoding = 6; string payload_type = 7;
                     bytes payload = 8; string LogIDNew = 9; }

method 0 = control (ping / pong), 1 = data (an event, or a card callback).
"""
from __future__ import annotations

from dataclasses import dataclass, field

CONTROL, DATA = 0, 1


class DecodeError(ValueError):
    pass


def _varint(n: int) -> bytes:
    if n < 0:   # int32 negatives are written as 10-byte two's complement
        n &= (1 << 64) - 1
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        if n:
            out.append(b | 0x80)
        else:
            out.append(b)
            return bytes(out)


def _read_varint(buf: bytes, i: int) -> tuple[int, int]:
    shift = n = 0
    while True:
        if i >= len(buf):
            raise DecodeError("truncated varint")
        b = buf[i]
        i += 1
        n |= (b & 0x7F) << shift
        if not b & 0x80:
            return n, i
        shift += 7
        if shift > 63:
            raise DecodeError("varint too long")


def _key(field_no: int, wire: int) -> bytes:
    return _varint(field_no << 3 | wire)


def _bytes_field(field_no: int, data: bytes) -> bytes:
    return _key(field_no, 2) + _varint(len(data)) + data


@dataclass
class Frame:
    seq_id: int = 0
    log_id: int = 0
    service: int = 0
    method: int = 0
    headers: list[tuple[str, str]] = field(default_factory=list)
    payload_encoding: str = ""
    payload_type: str = ""
    payload: bytes = b""
    log_id_new: str = ""

    def header(self, key: str, default: str = "") -> str:
        for k, v in self.headers:
            if k == key:
                return v
        return default

    def encode(self) -> bytes:
        out = bytearray()
        out += _key(1, 0) + _varint(self.seq_id)
        out += _key(2, 0) + _varint(self.log_id)
        out += _key(3, 0) + _varint(self.service)
        out += _key(4, 0) + _varint(self.method)
        for k, v in self.headers:
            out += _bytes_field(5, _bytes_field(1, k.encode()) + _bytes_field(2, v.encode()))
        if self.payload_encoding:
            out += _bytes_field(6, self.payload_encoding.encode())
        if self.payload_type:
            out += _bytes_field(7, self.payload_type.encode())
        if self.payload:
            out += _bytes_field(8, self.payload)
        if self.log_id_new:
            out += _bytes_field(9, self.log_id_new.encode())
        return bytes(out)

    @classmethod
    def decode(cls, buf: bytes) -> "Frame":
        f = cls()
        for no, val in _fields(buf):
            if no == 1:
                f.seq_id = val
            elif no == 2:
                f.log_id = val
            elif no == 3:
                f.service = _int32(val)
            elif no == 4:
                f.method = _int32(val)
            elif no == 5:
                k = v = ""
                for hno, hval in _fields(val):
                    if hno == 1:
                        k = hval.decode("utf-8", "replace")
                    elif hno == 2:
                        v = hval.decode("utf-8", "replace")
                f.headers.append((k, v))
            elif no == 6:
                f.payload_encoding = val.decode("utf-8", "replace")
            elif no == 7:
                f.payload_type = val.decode("utf-8", "replace")
            elif no == 8:
                f.payload = bytes(val)
            elif no == 9:
                f.log_id_new = val.decode("utf-8", "replace")
        return f


def _int32(v: int) -> int:
    v &= (1 << 64) - 1
    return v - (1 << 64) if v >= 1 << 63 else v


def _fields(buf: bytes):
    i = 0
    while i < len(buf):
        k, i = _read_varint(buf, i)
        no, wire = k >> 3, k & 7
        if wire == 0:
            v, i = _read_varint(buf, i)
            yield no, v
        elif wire == 2:
            n, i = _read_varint(buf, i)
            if i + n > len(buf):
                raise DecodeError("truncated field")
            yield no, buf[i:i + n]
            i += n
        elif wire == 1:
            i += 8
        elif wire == 5:
            i += 4
        else:
            raise DecodeError(f"wire type {wire}")
