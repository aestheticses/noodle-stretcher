"""V1 长文件流式 spool 的固定块 zstd 无损容器（待办 #2）。

设计约束（docs/PERFORMANCE.md 3.6/4、issue #2）：
- 不能写成一条连续压缩流：未压缩数据按固定大小切块（默认 2 MiB，1–4 MiB），
  每个块是一帧独立的 zstd（级别 1–3，默认 2）。
- 现有访问模式是「按偏移回写重叠区 + 顺序读取扫描/编码」。回写时只解压被触及的
  块 → 在字节上改 → 重压并追加新记录，索引指向新记录；其它块不重压。
- 失败回退：zstandard 不可用、压缩器初始化失败或某次压缩抛异常时，该块（以及
  之后的所有块）以未压缩记录存进同一容器；读取端按记录头区分，数据不丢。
- 写完后调用方负责删除临时文件（close 只关句柄）；v18 的 finally 在完成/异常/
  取消时都会 close + unlink。
- 容器是临时文件，不追求跨进程可恢复；索引（块记录位置）只保存在内存里。
"""
from __future__ import annotations

import os
import struct

import numpy as np

# 生产默认：2 MiB 固定未压缩块，zstd 2 级（要求区间 1–4 MiB / 1–3 级）。
DEFAULT_BLOCK_BYTES = 2 * 1024 * 1024
DEFAULT_LEVEL = 2
MIN_BLOCK_BYTES = 1 * 1024 * 1024
MAX_BLOCK_BYTES = 4 * 1024 * 1024

# 记录头：flag(1=zstd, 0=raw) / stored_len(u32) / raw_len(u32)
_REC_HDR = struct.Struct("<BII")
_FLAG_RAW = 0
_FLAG_ZSTD = 1


def _make_codec(level):
    """返回 (compressor, decompressor)；zstandard 不可用时返回 (None, None)。"""
    try:
        import zstandard as _zstd
    except Exception:
        return None, None
    try:
        return (_zstd.ZstdCompressor(level=int(level)),
                _zstd.ZstdDecompressor())
    except Exception:
        return None, None


class ChunkedZstdSpool:
    """固定块 zstd 随机读写 spool（可选按帧字节位置 byte-shuffle）。

    支持的接口（与 v18 流式路径用到的普通文件操作对应）：
    - ``write_at(offset, data)``：按偏移写，可越过当前末尾（空洞补零）。
    - ``read_at(offset, length)``：按偏移读，越界部分截短。
    - ``size`` / ``close()`` / ``flush()`` / ``stats()``。
    """

    def __init__(self, path, block_bytes=DEFAULT_BLOCK_BYTES,
                 level=DEFAULT_LEVEL, shuffle_lanes=1):
        block_bytes = int(block_bytes)
        level = int(level)
        shuffle_lanes = int(shuffle_lanes)
        if block_bytes <= 0:
            raise ValueError("block_bytes must be positive")
        if not 1 <= level <= 3:
            raise ValueError("zstd level must be 1..3, got %r" % (level,))
        if shuffle_lanes < 1:
            raise ValueError("shuffle_lanes must be >= 1, got %r"
                             % (shuffle_lanes,))
        self.path = os.fspath(path)
        self.block_bytes = block_bytes
        self.level = level
        self.shuffle_lanes = shuffle_lanes
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_TRUNC, 0o600)
        self._fh = os.fdopen(fd, "w+b", buffering=0)
        self._size = 0                 # 逻辑（未压缩）字节数
        self._append_pos = 0           # 文件尾（下一条记录写这里）
        self._live_bytes = 0           # 有效记录（头+负载）字节数
        self._peak_disk_bytes = 0
        # 每块 [rec_off, stored_len, raw_len, flag, slot_capacity] 或 None
        self._entries = []
        self._zstd_blocks = 0
        self._raw_blocks = 0
        self._raw_incompressible = 0
        self._compress_failures = 0
        self._cctx, self._dctx = _make_codec(level)
        self._closed = False

    # ------------------------------------------------------------------ 低层 IO
    def _read_raw(self, offset, n):
        if n <= 0:
            return b""
        self._fh.seek(int(offset))
        chunks = []
        remaining = int(n)
        while remaining > 0:
            b = self._fh.read(remaining)
            if not b:
                break
            chunks.append(b)
            remaining -= len(b)
        return b"".join(chunks) if len(chunks) != 1 else chunks[0]

    def _write_raw(self, offset, data):
        mv = memoryview(data)
        pos = int(offset)
        total = 0
        while total < len(mv):
            self._fh.seek(pos + total)
            written = self._fh.write(mv[total:])
            if written is None:
                written = len(mv) - total
            if written <= 0:
                raise OSError("short write to spool")
            total += int(written)
        return total

    # ------------------------------------------------------------------ 块编解码
    def _shuffle_bytes(self, data):
        """把每帧 shuffle_lanes 个字节按字节位置排成平面（可逆）。"""
        lanes = self.shuffle_lanes
        if lanes <= 1:
            return data
        n = (len(data) // lanes) * lanes
        if n == 0:
            return bytes(data)
        arr = np.frombuffer(data, dtype=np.uint8, count=n).reshape(-1, lanes)
        return arr.T.tobytes() + bytes(data[n:])

    def _unshuffle_bytes(self, data):
        lanes = self.shuffle_lanes
        if lanes <= 1:
            return data
        n = (len(data) // lanes) * lanes
        if n == 0:
            return bytes(data)
        arr = np.frombuffer(data, dtype=np.uint8, count=n).reshape(lanes, -1)
        return arr.T.tobytes() + bytes(data[n:])

    def _encode_block(self, block):
        """返回 (flag, payload)；任何 zstd 异常都退化为未压缩记录。"""
        if self._cctx is not None:
            try:
                payload = self._cctx.compress(self._shuffle_bytes(block))
                if len(payload) < len(block):
                    return _FLAG_ZSTD, payload
                self._raw_incompressible += 1
                return _FLAG_RAW, block
            except Exception:
                self._compress_failures += 1
                self._cctx = None
        return _FLAG_RAW, block

    def _decode_block(self, stored, flag, raw_len):
        if flag == _FLAG_RAW:
            if len(stored) != raw_len:
                raise RuntimeError("raw spool block length mismatch")
            return stored
        if flag != _FLAG_ZSTD:
            raise RuntimeError("unknown spool block flag %r" % (flag,))
        if self._dctx is None:
            raise RuntimeError("zstandard unavailable for compressed spool block")
        data = self._dctx.decompress(stored, max_output_size=raw_len)
        if len(data) != raw_len:
            raise RuntimeError("zstd spool block length mismatch")
        return self._unshuffle_bytes(data)

    def _read_block(self, bi):
        """读某块未压缩字节；未写过返回 None。"""
        if bi < 0 or bi >= len(self._entries):
            return None
        ent = self._entries[bi]
        if ent is None:
            return None
        rec_off, stored_len, raw_len, flag, _cap = ent
        payload = self._read_raw(rec_off + _REC_HDR.size, stored_len)
        if len(payload) != stored_len:
            raise RuntimeError("truncated spool record")
        return self._decode_block(payload, flag, raw_len)

    def _store_block(self, bi, block):
        flag, payload = self._encode_block(block)
        rec_size = _REC_HDR.size + len(payload)
        while len(self._entries) <= bi:
            self._entries.append(None)
        old = self._entries[bi]
        if old is not None and (rec_size <= old[4]
                                or old[0] + old[4] == self._append_pos):
            # 原位复用旧记录槽：新记录放得下，或旧槽正好在文件尾（可扩展）。
            self._write_slot(old, flag, payload, block, rec_size)
        else:
            done = False
            old_rec_size = (_REC_HDR.size + old[1]) if old is not None else 0
            live_after_old = self._live_bytes - old_rec_size
            predicted_garbage = self._append_pos - live_after_old
            # 回写/覆盖会留下失效记录；在写新记录前原地压实，避免临时盘被撑到
            # 未压缩大小以上。条件：新记录可能把文件推过未压缩大小，或失效字节
            #（含旧槽）已超过 max(1 块, 活数据/4)。
            if predicted_garbage > 0 and (
                    self._append_pos + rec_size > self._size
                    or predicted_garbage > max(self.block_bytes,
                                               max(0, live_after_old) // 4)):
                if old is not None:
                    # 把待覆盖块放到文件尾，再原位覆盖/扩展：旧记录不会与新记录
                    # 同时存在，峰值不会被重复块撑过未压缩大小。
                    self._compact(keep_last=bi)
                    old = self._entries[bi]
                    self._write_slot(old, flag, payload, block, rec_size)
                    done = True
                else:
                    self._compact()
            if not done:
                if old is not None:
                    live_after_old = (self._live_bytes
                                      - (_REC_HDR.size + old[1]))
                off = self._append_pos
                self._write_raw(
                    off, _REC_HDR.pack(flag, len(payload), int(len(block))))
                if payload:
                    self._write_raw(off + _REC_HDR.size, payload)
                self._append_pos = off + rec_size
                if self._append_pos > self._peak_disk_bytes:
                    self._peak_disk_bytes = self._append_pos
                self._entries[bi] = [off, len(payload), len(block), flag,
                                     rec_size]
                self._live_bytes = live_after_old + rec_size
        if flag == _FLAG_ZSTD:
            self._zstd_blocks += 1
        else:
            self._raw_blocks += 1

    def _write_slot(self, ent, flag, payload, block, rec_size):
        """在已有记录槽内写新记录；新记录更大且槽在文件尾时顺带扩展。"""
        rec_off = ent[0]
        self._write_raw(rec_off,
                        _REC_HDR.pack(flag, len(payload), int(len(block))))
        if payload:
            self._write_raw(rec_off + _REC_HDR.size, payload)
        old_rec_size = _REC_HDR.size + ent[1]
        ent[1] = len(payload)
        ent[2] = len(block)
        ent[3] = flag
        if rec_size > ent[4]:
            ent[4] = rec_size
            new_end = rec_off + rec_size
            if new_end > self._append_pos:
                self._append_pos = new_end
                if self._append_pos > self._peak_disk_bytes:
                    self._peak_disk_bytes = self._append_pos
        self._live_bytes += rec_size - old_rec_size

    def _compact(self, keep_last=None):
        """原地压实：按块顺序把有效记录搬到文件头，然后截断尾部垃圾。"""
        # 记录按追加顺序分布在文件里，与块号顺序不一定一致（回写会追加到尾部）。
        # 必须按旧记录偏移升序搬，才能保证写入位置永远不越过尚未读取的旧记录。
        order = sorted((ent[0], bi) for bi, ent in enumerate(self._entries)
                       if ent is not None)
        keep_payload = None
        keep_ent = None
        if (keep_last is not None and 0 <= keep_last < len(self._entries)
                and self._entries[keep_last] is not None):
            # keep_last 指定要放到文件尾的块（下一步原位覆盖/扩展它）。先把它的
            # 旧负载读进内存，搬其它块时才可以安全地跳过它。
            keep_ent = self._entries[keep_last]
            keep_payload = self._read_raw(
                keep_ent[0] + _REC_HDR.size, keep_ent[1])
            if len(keep_payload) != keep_ent[1]:
                raise RuntimeError("truncated spool record during compaction")
            order = [(off, bi) for off, bi in order if bi != keep_last]
        new_entries = list(self._entries)
        write_pos = 0
        for _old_off, bi in order:
            ent = self._entries[bi]
            rec_off, stored_len, raw_len, flag, _cap = ent
            payload = self._read_raw(rec_off + _REC_HDR.size, stored_len)
            if len(payload) != stored_len:
                raise RuntimeError("truncated spool record during compaction")
            self._write_raw(write_pos,
                            _REC_HDR.pack(flag, stored_len, raw_len))
            if payload:
                self._write_raw(write_pos + _REC_HDR.size, payload)
            new_entries[bi] = [write_pos, stored_len, raw_len, flag,
                               _REC_HDR.size + stored_len]
            write_pos += _REC_HDR.size + stored_len
        if keep_ent is not None:
            rec_off, stored_len, raw_len, flag, _cap = keep_ent
            self._write_raw(write_pos,
                            _REC_HDR.pack(flag, stored_len, raw_len))
            if keep_payload:
                self._write_raw(write_pos + _REC_HDR.size, keep_payload)
            new_entries[keep_last] = [write_pos, stored_len, raw_len, flag,
                                      _REC_HDR.size + stored_len]
            write_pos += _REC_HDR.size + stored_len
        self._fh.truncate(write_pos)
        self._entries = new_entries
        self._append_pos = write_pos
        self._live_bytes = write_pos

    # ------------------------------------------------------------------ 公开接口
    @property
    def size(self):
        return self._size

    def write_at(self, offset, data):
        offset = int(offset)
        if offset < 0:
            raise ValueError("negative offset")
        mv = memoryview(data).cast("B")
        length = len(mv)
        if length == 0:
            return 0
        end = offset + length
        if offset > self._size:
            # 与普通文件 seek 后 write 一致：中间空洞补零。
            pos = self._size
            self._size = offset
            while pos < offset:
                take = min(self.block_bytes, offset - pos)
                self._write_span(pos, bytes(take))
                pos += take
        # 先把逻辑末尾推进到本次写完后的大小：_store_block 的压实判断需要用
        # 写完后的未压缩大小做阈值，否则大块写入期间临时盘会被撑过未压缩大小。
        if end > self._size:
            self._size = end
        self._write_span(offset, mv)
        return length

    def _write_span(self, offset, mv):
        bb = self.block_bytes
        pos = int(offset)
        total = len(mv)
        done = 0
        while done < total:
            bi = pos // bb
            within = pos - bi * bb
            take = min(bb - within, total - done)
            piece = bytes(mv[done:done + take])
            if within == 0 and take == bb:
                block = piece
            else:
                cur = self._read_block(bi)
                need = within + take
                if cur is None:
                    cur = bytes(need)
                elif len(cur) < need:
                    cur = cur + bytes(need - len(cur))
                block = cur[:within] + piece + cur[within + take:]
            self._store_block(bi, block)
            pos += take
            done += take

    def read_at(self, offset, length):
        offset = int(offset)
        length = int(length)
        if length <= 0 or offset < 0 or offset >= self._size:
            return b""
        end = min(self._size, offset + length)
        bb = self.block_bytes
        pos = offset
        out = bytearray()
        while pos < end:
            bi = pos // bb
            within = pos - bi * bb
            take = min(bb - within, end - pos)
            blk = self._read_block(bi)
            if blk is None:
                out += bytes(take)
            else:
                piece = blk[within:within + take]
                if len(piece) < take:
                    piece = piece + bytes(take - len(piece))
                out += piece
            pos += take
        return bytes(out)

    def flush(self):
        if not self._closed:
            self._fh.flush()

    def close(self):
        if not self._closed:
            self._closed = True
            self._fh.close()

    def stats(self):
        if self._zstd_blocks and not self._raw_blocks:
            codec = "zstd"
        elif self._zstd_blocks:
            codec = "mixed"
        else:
            codec = "raw"
        return {
            "codec": codec,
            "block_bytes": self.block_bytes,
            "level": self.level,
            "shuffle_lanes": self.shuffle_lanes,
            "block_count": len(self._entries),
            "zstd_blocks": self._zstd_blocks,
            "raw_blocks": self._raw_blocks,
            "raw_incompressible_blocks": self._raw_incompressible,
            "compress_failures": self._compress_failures,
            "uncompressed_bytes": self._size,
            "stored_bytes": self._live_bytes,
            "disk_bytes": self._append_pos,
            "peak_disk_bytes": self._peak_disk_bytes,
            "garbage_bytes": max(0, self._append_pos - self._live_bytes),
        }
