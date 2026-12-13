# -*- coding: utf-8 -*-
"""零第三方 Parquet 重依赖的轻量级纯 Python Parquet 读取器（用于 HF 数据集直连）。

仅支持扁平表（无嵌套重复列）的常见编码（PLAIN / RLE / RLE_DICTIONARY）
与压缩（UNCOMPRESSED / SNAPPY / GZIP / ZSTD），专为 `lmarena-ai/leaderboard-dataset`
等 Hugging Face `latest-*.parquet` 分片在 datasets-server 503/限流时直读设计。
"""
import struct
import zlib

try:
    import zstandard
except ImportError:  # pragma: no cover
    zstandard = None


try:
    import _xy_native as _native
except (ImportError, OSError):
    _native = None


def _fast(name, raw, *args):
    if type(raw) is not bytes:
        return None
    decode = getattr(_native, name, None)
    if decode is None:
        return None
    try:
        return decode(raw, *args)
    except (TypeError, ValueError, OverflowError, RecursionError, RuntimeError):
        return None


def unsnappy(src):
    """解压 Snappy 原始块。"""
    native = _fast("public_unsnappy", src)
    if native is not None:
        return native
    pos = 0
    shift = 0
    ulen = 0
    while True:
        b = src[pos]
        pos += 1
        ulen |= (b & 0x7F) << shift
        if not (b & 0x80):
            break
        shift += 7
    out = bytearray()
    while pos < len(src):
        tag = src[pos]
        pos += 1
        kind = tag & 0x03
        if kind == 0:
            n = tag >> 2
            if n < 60:
                ln = n + 1
            else:
                nb = n - 59
                ln = int.from_bytes(src[pos:pos + nb], "little") + 1
                pos += nb
            out.extend(src[pos:pos + ln])
            pos += ln
        else:
            if kind == 1:
                ln = ((tag >> 2) & 0x07) + 4
                off = ((tag >> 5) << 8) | src[pos]
                pos += 1
            elif kind == 2:
                ln = (tag >> 2) + 1
                off = int.from_bytes(src[pos:pos + 2], "little")
                pos += 2
            else:
                ln = (tag >> 2) + 1
                off = int.from_bytes(src[pos:pos + 4], "little")
                pos += 4
            if off <= 0 or off > len(out):
                raise ValueError(f"非法 Snappy 回溯偏移: {off}")
            for _ in range(ln):
                out.append(out[-off])
    return bytes(out)


def _read_varint(buf, pos):
    res = shift = 0
    while True:
        b = buf[pos]
        pos += 1
        res |= (b & 0x7F) << shift
        if not (b & 0x80):
            return res, pos
        shift += 7


def _zigzag(n):
    return (n >> 1) ^ -(n & 1)


def _decode_struct(buf, pos):
    if type(buf) is bytes and type(pos) is int and 0 <= pos < len(buf):
        native = _fast("public_compact_struct", buf, pos)
        if native is not None:
            return native
    out, fid = {}, 0
    while pos < len(buf):
        b = buf[pos]
        pos += 1
        if b == 0:
            break
        t, delta = b & 0x0F, b >> 4
        if delta:
            fid += delta
        else:
            z, pos = _read_varint(buf, pos)
            fid = _zigzag(z)
        val, pos = _decode_val(buf, pos, t)
        out[fid] = val
    return out, pos


def _decode_val(buf, pos, t):
    if t in (1, 2):
        return t == 1, pos
    if t == 3:
        return struct.unpack_from("b", buf, pos)[0], pos + 1
    if t in (4, 5, 6):
        z, pos = _read_varint(buf, pos)
        return _zigzag(z), pos
    if t == 7:
        return struct.unpack_from("<d", buf, pos)[0], pos + 8
    if t == 8:
        ln, pos = _read_varint(buf, pos)
        return buf[pos:pos + ln], pos + ln
    if t in (9, 10):
        hdr = buf[pos]
        pos += 1
        sz, et = hdr >> 4, hdr & 0x0F
        if sz == 15:
            sz, pos = _read_varint(buf, pos)
        arr = []
        for _ in range(sz):
            v, pos = _decode_val(buf, pos, et)
            arr.append(v)
        return arr, pos
    if t == 11:
        hdr = buf[pos]
        pos += 1
        if hdr == 0:
            return {}, pos
        sz, pos = _read_varint(buf, pos - 1)
        kv = buf[pos]
        pos += 1
        kt, vt = kv >> 4, kv & 0x0F
        d = {}
        for _ in range(sz):
            k, pos = _decode_val(buf, pos, kt)
            v, pos = _decode_val(buf, pos, vt)
            d[k] = v
        return d, pos
    if t == 12:
        return _decode_struct(buf, pos)
    raise ValueError(f"不支持的 Thrift Compact 类型: {t}")


def _decompress(raw, codec):
    if codec == 0:
        return raw
    if codec == 1:
        return unsnappy(raw)
    if codec == 2:
        return zlib.decompress(raw, 16 + zlib.MAX_WBITS)
    if codec == 6 and zstandard is not None:
        return zstandard.ZstdDecompressor().decompress(raw)
    raise ValueError(f"不支持的 Parquet 压缩格式: {codec}")


def _decode_rle_hybrid(buf, bit_width, num_vals):
    if (type(bit_width) is int and 0 < bit_width <= 32
            and type(num_vals) is int and 0 <= num_vals <= 1_000_000):
        native = _fast("public_rle_values", buf, bit_width, num_vals)
        if native is not None:
            return native
    if bit_width == 0:
        return [0] * num_vals
    out = []
    pos = 0
    mask = (1 << bit_width) - 1
    while len(out) < num_vals and pos < len(buf):
        hdr, pos = _read_varint(buf, pos)
        if hdr & 1:
            n_groups = hdr >> 1
            total_bits = n_groups * 8 * bit_width
            n_bytes = (total_bits + 7) // 8
            chunk = buf[pos:pos + n_bytes]
            pos += n_bytes
            acc = int.from_bytes(chunk, "little")
            for i in range(n_groups * 8):
                if len(out) >= num_vals:
                    break
                out.append((acc >> (i * bit_width)) & mask)
        else:
            count = hdr >> 1
            n_bytes = (bit_width + 7) // 8
            val = int.from_bytes(buf[pos:pos + n_bytes], "little")
            pos += n_bytes
            out.extend([val] * min(count, num_vals - len(out)))
    return out


def _decode_plain(buf, ptype, count):
    if (type(ptype) is int and ptype in (0, 1, 2, 4, 5, 6)
            and type(count) is int and 0 <= count <= 1_000_000):
        native = _fast("public_plain_values", buf, ptype, count)
        if native is not None:
            return native
    vals = []
    pos = 0
    if ptype == 6:
        for _ in range(count):
            ln = struct.unpack_from("<I", buf, pos)[0]
            pos += 4
            vals.append(buf[pos:pos + ln].decode("utf-8", "replace"))
            pos += ln
    elif ptype == 5:
        for _ in range(count):
            vals.append(struct.unpack_from("<d", buf, pos)[0])
            pos += 8
    elif ptype == 4:
        for _ in range(count):
            vals.append(struct.unpack_from("<f", buf, pos)[0])
            pos += 4
    elif ptype == 2:
        for _ in range(count):
            vals.append(struct.unpack_from("<q", buf, pos)[0])
            pos += 8
    elif ptype == 1:
        for _ in range(count):
            vals.append(struct.unpack_from("<i", buf, pos)[0])
            pos += 4
    elif ptype == 0:
        for i in range(count):
            vals.append(bool((buf[i >> 3] >> (i & 7)) & 1))
    else:
        raise ValueError(f"不支持的 Parquet 物理类型: {ptype}")
    return vals


def read_parquet(raw):
    """解码扁平 Parquet 字节流为字典行列表。"""
    if len(raw) < 12 or raw[:4] != b"PAR1" or raw[-4:] != b"PAR1":
        raise ValueError("不是合法的 Parquet 文件")
    flen = struct.unpack("<I", raw[-8:-4])[0]
    meta, _ = _decode_struct(raw[-8 - flen:-8], 0)
    schema = meta.get(2) or []
    col_rep = {}
    for elem in schema[1:]:
        name = elem[4].decode("utf-8", "replace") if isinstance(elem.get(4), bytes) else elem.get(4)
        if name:
            col_rep[name] = elem.get(3, 1)

    rows = []
    for rg in (meta.get(4) or []):
        rg_rows = rg.get(3, 0)
        if not rg_rows:
            continue
        cols_data = {}
        for col in (rg.get(1) or []):
            cm = col.get(3) or {}
            path = cm.get(3) or []
            raw_name = path[-1] if path else b""
            cname = raw_name.decode("utf-8", "replace") if isinstance(raw_name, bytes) else str(raw_name)
            ptype = cm[1]
            codec = cm[4]
            total_csize = cm[7]
            data_off = cm[9]
            dict_off = cm.get(11)
            start = min(dict_off, data_off) if (dict_off is not None and dict_off >= 0) else data_off
            end = start + total_csize
            pos = start
            dictionary = None
            col_vals = []
            max_def = 1 if col_rep.get(cname, 1) == 1 else 0

            while pos < end and len(col_vals) < rg_rows:
                ph, pos = _decode_struct(raw, pos)
                pt = ph[1]
                c_sz = ph[3]
                if pt == 3:
                    dph2 = ph[8]
                    def_len = dph2[5]
                    rep_len = dph2[6]
                    is_comp = dph2.get(7, True)
                    levels = raw[pos:pos + rep_len + def_len]
                    body_raw = raw[pos + rep_len + def_len:pos + c_sz]
                    body = _decompress(body_raw, codec) if is_comp else body_raw
                    pos += c_sz
                    n_vals = dph2[1]
                    n_nulls = dph2[2]
                    defs = _decode_rle_hybrid(levels[rep_len:], 1, n_vals) if max_def > 0 else None
                    n_non_null = n_vals - n_nulls
                    enc = dph2[4]
                    if enc in (2, 8):
                        bw = body[0]
                        idxs = _decode_rle_hybrid(body[1:], bw, n_non_null)
                        non_null = [dictionary[i] for i in idxs]
                    else:
                        non_null = _decode_plain(body, ptype, n_non_null)
                    if defs is None:
                        col_vals.extend(non_null)
                    else:
                        it = iter(non_null)
                        col_vals.extend(next(it) if d == max_def else None for d in defs)
                    continue

                page_bytes = _decompress(raw[pos:pos + c_sz], codec)
                pos += c_sz
                if pt == 2:
                    dph = ph[7]
                    dictionary = _decode_plain(page_bytes, ptype, dph[1])
                elif pt == 0:
                    dph = ph[5]
                    n_vals = dph[1]
                    enc = dph[2]
                    p = 0
                    if max_def > 0:
                        def_len = struct.unpack_from("<I", page_bytes, p)[0]
                        p += 4
                        defs = _decode_rle_hybrid(page_bytes[p:p + def_len], 1, n_vals)
                        p += def_len
                        n_non_null = sum(1 for d in defs if d == max_def)
                    else:
                        defs = None
                        n_non_null = n_vals
                    if enc in (2, 8):
                        bw = page_bytes[p]
                        p += 1
                        idxs = _decode_rle_hybrid(page_bytes[p:], bw, n_non_null)
                        non_null = [dictionary[i] for i in idxs]
                    else:
                        non_null = _decode_plain(page_bytes[p:], ptype, n_non_null)
                    if defs is None:
                        col_vals.extend(non_null)
                    else:
                        it = iter(non_null)
                        col_vals.extend(next(it) if d == max_def else None for d in defs)
            cols_data[cname] = col_vals

        for i in range(rg_rows):
            rows.append({k: cols_data[k][i] if i < len(cols_data[k]) else None for k in cols_data})
    return rows
