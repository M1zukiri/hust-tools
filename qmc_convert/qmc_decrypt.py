# -*- coding: utf-8 -*-
"""QQ 音乐加密音频（QMC1 / QMC2）解密核心。

支持:
  QMC1 : .qmc0 .qmc2 .qmc3 .qmcflac .qmcogg          （固定种子 XOR，无需密钥）
  QMC2 : .mflac .mflac0 .mflach .mgg .mgg0 .mgg1 .mggl
           尾部 EncV2 / QTag / V1                    （离线可解）
           尾部 musicex（QQ 音乐 ≥ 19.57）            （需 ekey）

算法依据 ownlight6/qmc-decoder 与 jixunmoe/tc_tea。
"""

import base64
import math
import os
import struct

# ============================================================
# TC-TEA (腾讯 TEA 变体) —— ECB 单块 + CBC 带腾讯 padding
# ============================================================

TEA_ROUNDS = 16
TEA_DELTA = 0x9E3779B9
TEA_SUM = (TEA_DELTA * TEA_ROUNDS) & 0xFFFFFFFF  # 0xE3779B90
M32 = 0xFFFFFFFF

# ---- numba 加速 (可选) ----
try:
    import numpy as np
    from numba import njit
    _NUMBA_READY = True
except ImportError:
    np = None
    njit = None
    _NUMBA_READY = False

if _NUMBA_READY:
    @njit(cache=True, nogil=True)
    def _rc4_other_nb(key, hash_base, max_mod, s_init, buf, pos, count, offset):
        n = key.shape[0]
        sid = offset // 0x1400
        sid_small = sid & 0x1FF
        seed = key[sid_small]
        if seed == 0:
            seg_low = 511
        else:
            seg_low = int(hash_base / ((sid + 1) * seed) * 100.0) & 0x1FF
        discard = seg_low + (offset % 0x1400)
        s = s_init.copy()
        j = 0
        k = 0
        for _ in range(discard):
            j = (j + 1) % n
            k = (s[j] + k) % n
            tmp = s[j]
            s[j] = s[k]
            s[k] = tmp
        for i in range(count):
            j = (j + 1) % n
            k = (s[j] + k) % n
            tmp = s[j]
            s[j] = s[k]
            s[k] = tmp
            buf[pos + i] ^= s[(s[j] + s[k]) % n]

    @njit(cache=True, nogil=True)
    def _rc4_decrypt_nb(key, hash_base, max_mod, s_init, buf, offset):
        n = key.shape[0]
        length = buf.shape[0]
        pos = 0
        off = offset
        if off < 0x80:
            take = min(length, 0x80 - off)
            for i in range(take):
                o = off + i
                key1 = key[o % n]
                if key1 == 0:
                    key2 = max_mod
                else:
                    key2 = int(hash_base / ((o + 1) * key1) * 100.0) % n
                buf[pos + i] ^= key[key2]
            pos += take
            length -= take
            off += take
        align = off % 0x1400
        if align != 0:
            take = min(length, 0x1400 - align)
            _rc4_other_nb(key, hash_base, max_mod, s_init, buf, pos, take, off)
            pos += take
            length -= take
            off += take
        while length > 0x1400:
            _rc4_other_nb(key, hash_base, max_mod, s_init, buf, pos, 0x1400, off)
            pos += 0x1400
            length -= 0x1400
            off += 0x1400
        if length > 0:
            _rc4_other_nb(key, hash_base, max_mod, s_init, buf, pos, length, off)


def _round(value, sum_, k1, k2):
    """ecb_single_round 的无符号 32 位等价实现。"""
    left = ((value << 4) + k1) & M32
    right = ((value >> 5) + k2) & M32
    mid = (sum_ + value) & M32
    return (left ^ mid ^ right) & M32


class TeaCBC:
    """腾讯 TEA CBC 模式（含腾讯私有 padding 结构）。"""

    def __init__(self, key):
        if isinstance(key, str):
            key = key.encode('latin-1')
        self.k = list(struct.unpack('>4I', key[:16]))

    def _decrypt_block(self, block):
        y = int.from_bytes(block[0:4], 'big')
        z = int.from_bytes(block[4:8], 'big')
        k = self.k
        s = TEA_SUM
        for _ in range(TEA_ROUNDS):
            z = (z - _round(y, s, k[2], k[3])) & M32
            y = (y - _round(z, s, k[0], k[1])) & M32
            s = (s - TEA_DELTA) & M32
        return y.to_bytes(4, 'big') + z.to_bytes(4, 'big')

    def decrypt(self, buf):
        n = len(buf)
        if n < 10 or n % 8 != 0:
            raise ValueError('tc_tea: 输入长度必须是 8 的倍数且 >= 10 (got %d)' % n)
        out = bytearray(buf)
        iv1 = bytearray(8)
        iv2 = bytearray(8)
        next_iv1 = bytearray(8)
        for i in range(0, n, 8):
            block = bytearray(out[i:i + 8])
            next_iv1[:] = block
            for j in range(8):
                block[j] ^= iv2[j]
            block = bytearray(self._decrypt_block(block))
            iv2[:] = block
            for j in range(8):
                block[j] ^= iv1[j]
            iv1[:] = next_iv1
            out[i:i + 8] = block
        pad_size = out[0] & 7
        start = 1 + pad_size + 2
        end = n - 7
        if end <= start or any(out[end:n]):
            raise ValueError('tc_tea: padding 校验失败（密钥错误或数据损坏）')
        return bytes(out[start:end])


# ============================================================
# QMC2 密钥推导
# ============================================================

ENCV2_PREFIX = b'QQMusic EncV2,Key:'
ENCV2_STAGE1_KEY = b'386ZJY!@#*$%^&)('
ENCV2_STAGE2_KEY = b'**#!(#$%&^a1cZ,T'


def simple_make_key(seed, size):
    out = bytearray(size)
    for i in range(size):
        value = float(seed) + float(i) * 0.1
        v = int(100.0 * abs(math.tan(value)))
        out[i] = v if 0 <= v <= 255 else (0 if v < 0 else 255)
    return bytes(out)


def derive_tea_key(header8):
    sk = simple_make_key(106, 8)
    tea_key = bytearray(16)
    for i in range(0, 16, 2):
        tea_key[i] = sk[i // 2]
        tea_key[i + 1] = header8[i // 2]
    return bytes(tea_key)


def parse_ekey(ekey):
    """base64 ekey -> QMC2 原始密钥字节。"""
    ekey = ekey.strip('\x00').strip()
    decoded = base64.b64decode(ekey)
    if not decoded:
        raise ValueError('ekey 解码为空')

    if decoded.startswith(ENCV2_PREFIX):
        blob = decoded[len(ENCV2_PREFIX):]
        stage1 = TeaCBC(ENCV2_STAGE1_KEY).decrypt(blob)
        stage2 = TeaCBC(ENCV2_STAGE2_KEY).decrypt(stage1)
        decoded = base64.b64decode(stage2)

    if len(decoded) < 8:
        raise ValueError('密钥过短 (<8 字节)')

    header, body = decoded[:8], decoded[8:]
    if not body:
        return header

    tea_key = derive_tea_key(header)
    try:
        body_dec = TeaCBC(tea_key).decrypt(body)
    except ValueError:
        # TC-TEA 失败 -> 视为 API 返回的裸密钥，直接整体使用
        return decoded
    return header + body_dec


# ============================================================
# QMC2 两种密码
# ============================================================

class Qmc2Map:
    """密钥长度 <= 300 时使用 Map XOR。"""

    def __init__(self, key):
        self.key = key

    @staticmethod
    def _scramble(value, index):
        rot = (index + 4) & 0b111
        left = (value << rot) & 0xFF
        right = (value & 0xFF) >> rot
        return (left | right) & 0xFF

    def _map_l(self, offset):
        if offset > 0x7FFF:
            offset %= 0x7FFF
        index = (offset * offset + 71214) % len(self.key)
        return self._scramble(self.key[index], index)

    def _period_masks(self):
        """mask 只在 offset 0..0x7FFF 上变化，预计算整段。"""
        cached = getattr(self, '_masks', None)
        if cached is not None:
            return cached
        try:
            import numpy as np
            n = len(self.key)
            off = np.arange(0x8000, dtype=np.int64)
            idx = (off * off + 71214) % n
            rot = (idx + 4) & 7
            vals = np.frombuffer(self.key, dtype=np.uint8)[idx].astype(np.uint16)
            left = (vals << rot) & 0xFF
            right = (vals >> rot) & 0xFF
            cached = ((left | right) & 0xFF).astype(np.uint8)
        except ImportError:
            cached = bytes(self._map_l(i) for i in range(0x8000))
        self._masks = cached
        return cached

    def decrypt(self, offset, buf):
        n = len(buf)
        if n == 0:
            return buf
        masks = self._period_masks()
        try:
            import numpy as np
            if isinstance(masks, np.ndarray):
                offs = np.arange(offset, offset + n, dtype=np.int64)
                offs = np.where(offs > 0x7FFF, offs % 0x7FFF, offs)
                arr = np.frombuffer(memoryview(buf), dtype=np.uint8)
                arr ^= masks[offs]
                return buf
        except ImportError:
            pass
        table = bytes(masks) if isinstance(masks, (bytes, bytearray)) else masks.tobytes()
        for i in range(n):
            o = offset + i
            if o > 0x7FFF:
                o %= 0x7FFF
            buf[i] ^= table[o]
        return buf


class Qmc2Rc4:
    """密钥长度 > 300 时使用修改版 RC4。"""

    FIRST_SEG = 0x80
    OTHER_SEG = 0x1400

    def __init__(self, key):
        self.key = key
        n = len(key)
        if n > 256:
            s = bytearray(range(256))
            s.extend((i & 0xFF) for i in range(n - 256))
        else:
            s = bytearray(range(n))
        self.s = s
        self.n = n
        j = 0
        for i in range(n):
            j = (j + s[i] + key[i]) % n
            s[i], s[j] = s[j], s[i]
        self.hash = self._calc_hash_base(key)
        # u64::MAX % n，用于 seed==0 时的饱和转换
        self.max_mod = ((1 << 64) - 1) % n
        if _NUMBA_READY:
            self._key_np = np.frombuffer(bytes(key), dtype=np.uint8)
            self._s_np = np.frombuffer(bytes(s), dtype=np.uint8).copy()

    @staticmethod
    def _calc_hash_base(data):
        h = 1
        for value in data:
            if value == 0:
                continue
            nh = (h * value) & M32
            if nh == 0 or nh <= h:
                break
            h = nh
        return h

    def _calc_segment_key(self, sid, seed):
        if seed == 0:
            return (1 << 64) - 1
        return int(self.hash / ((sid + 1) * seed) * 100.0)

    def _derive(self, s, j, k):
        n = self.n
        j = (j + 1) % n
        k = (s[j] + k) % n
        s[j], s[k] = s[k], s[j]
        return s[(s[j] + s[k]) % n], j, k

    def decrypt(self, offset, buf):
        if _NUMBA_READY:
            _rc4_decrypt_nb(self._key_np, self.hash, self.max_mod,
                            self._s_np, np.frombuffer(memoryview(buf), dtype=np.uint8), offset)
            return buf
        # 纯 Python 回退
        i = 0
        length = len(buf)
        if offset < self.FIRST_SEG:
            take = min(length, self.FIRST_SEG - offset)
            chunk = bytearray(buf[i:i + take])
            self._first_segment(offset, chunk)
            buf[i:i + take] = chunk
            i += take
            length -= take
            offset += take
        align = offset % self.OTHER_SEG
        if align != 0:
            take = min(length, self.OTHER_SEG - align)
            chunk = bytearray(buf[i:i + take])
            self._other_segment(offset, chunk)
            buf[i:i + take] = chunk
            i += take
            length -= take
            offset += take
        while length > self.OTHER_SEG:
            chunk = bytearray(buf[i:i + self.OTHER_SEG])
            self._other_segment(offset, chunk)
            buf[i:i + self.OTHER_SEG] = chunk
            i += self.OTHER_SEG
            length -= self.OTHER_SEG
            offset += self.OTHER_SEG
        if length > 0:
            chunk = bytearray(buf[i:i + length])
            self._other_segment(offset, chunk)
            buf[i:i + length] = chunk
        return buf

    def _first_segment(self, offset, buf):
        n = self.n
        for i in range(len(buf)):
            off = offset + i
            key1 = self.key[off % n]
            key2 = self._calc_segment_key(off, key1)
            buf[i] ^= self.key[key2 % n]

    def _other_segment(self, offset, buf):
        sid = offset // self.OTHER_SEG
        sid_small = sid & 0x1FF
        discard = self._calc_segment_key(sid, self.key[sid_small]) & 0x1FF
        discard += offset % self.OTHER_SEG
        s = bytearray(self.s)
        j = 0
        k = 0
        for _ in range(discard):
            _, j, k = self._derive(s, j, k)
        for i in range(len(buf)):
            v, j, k = self._derive(s, j, k)
            buf[i] ^= v


def make_crypto(ekey):
    key = parse_ekey(ekey)
    if len(key) > 300:
        return Qmc2Rc4(key), key
    return Qmc2Map(key), key


# ============================================================
# QMC1 (固定种子 XOR)
# ============================================================

# 官方 64 字节密钥表（源自 presburger/qmc-decoder 与 bczhc/qmc-decrypt）
_QMC1_KEY_TABLE = bytes([
    0xc3, 0x4a, 0xd6, 0xca, 0x90, 0x67, 0xf7, 0x52,
    0xd8, 0xa1, 0x66, 0x62, 0x9f, 0x5b, 0x09, 0x00,
    0xc3, 0x5e, 0x95, 0x23, 0x9f, 0x13, 0x11, 0x7e,
    0xd8, 0x92, 0x3f, 0xbc, 0x90, 0xbb, 0x74, 0x0e,
    0xc3, 0x47, 0x74, 0x3d, 0x90, 0xaa, 0x3f, 0x51,
    0xd8, 0xf4, 0x11, 0x84, 0x9f, 0xde, 0x95, 0x1d,
    0xc3, 0xc6, 0x09, 0xd5, 0x9f, 0xfa, 0x66, 0xf9,
    0xd8, 0xf0, 0xf7, 0xa0, 0x90, 0xa1, 0xd6, 0xf3,
])


def _qmc1_mask_at(offset):
    index = (offset % 0x7FFF) & 0x7F
    if index > 0x3F:
        index = (0x80 - index) & 0x3F
    return _QMC1_KEY_TABLE[index]


def decrypt_qmc1(buf):
    n = len(buf)
    if n == 0:
        return bytes(buf)
    if _NUMBA_READY:
        arr = np.frombuffer(memoryview(bytearray(buf)), dtype=np.uint8)
        out = bytearray(buf)
        oa = np.frombuffer(memoryview(out), dtype=np.uint8)
        oa ^= _qmc1_masks_np(n)
        return bytes(out)
    out = bytearray(buf)
    for i in range(n):
        out[i] ^= _qmc1_mask_at(i)
    return bytes(out)


_QMC1_MASKS_CACHE = None


def _qmc1_masks_np(n):
    global _QMC1_MASKS_CACHE
    if _QMC1_MASKS_CACHE is None:
        period = 0xFFFE  # 0x7FFF*2，覆盖同一 index 的往返
        offs = np.arange(period, dtype=np.int64)
        idx = (offs % 0x7FFF) & 0x7F
        idx = np.where(idx > 0x3F, (0x80 - idx) & 0x3F, idx)
        _QMC1_MASKS_CACHE = np.frombuffer(_QMC1_KEY_TABLE, dtype=np.uint8)[idx]
    if n <= len(_QMC1_MASKS_CACHE):
        return _QMC1_MASKS_CACHE[:n]
    reps = (n + len(_QMC1_MASKS_CACHE) - 1) // len(_QMC1_MASKS_CACHE)
    return np.tile(_QMC1_MASKS_CACHE, reps)[:n]


# ============================================================
# 尾部检测
# ============================================================

def read_utf16_le(data, offset, max_len):
    end = min(offset + max_len, len(data))
    chars = []
    i = offset
    while i + 1 < end:
        code = data[i] | (data[i + 1] << 8)
        if code == 0:
            break
        chars.append(code)
        i += 2
    return ''.join(chr(c) for c in chars)


B64_CHARS = set(b'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=')


def _detect_encv2(data):
    """识别 QMC2 EncV2 尾部: [base64][0x00][u32 = base64长度+1]"""
    n = len(data)
    if n < 16:
        return None
    sz = struct.unpack('<I', data[n - 4:])[0]
    if not (0 < sz < n) or data[n - 5] != 0:
        return None
    b64len = sz - 1
    start = n - 5 - b64len
    if start < 0:
        return None
    blob = data[start:n - 5]
    if not blob or not all(c in B64_CHARS for c in blob):
        return None
    try:
        dec = base64.b64decode(blob, validate=True)
    except Exception:
        return None
    if not dec.startswith(ENCV2_PREFIX):
        return None
    return {'type': 'encv2', 'ekey': blob.decode('ascii'),
            'audio_len': start, 'b64_len': b64len}


def detect_footer(data):
    n = len(data)
    if n < 8:
        return {'type': 'unknown'}

    if n >= 16 and data[n - 8:] == b'musicex\x00':
        version = struct.unpack('<I', data[n - 12:n - 8])[0]
        footer_size = struct.unpack('<I', data[n - 16:n - 12])[0]
        meta_size = footer_size - 16 if footer_size >= 16 else 0
        if version == 1 and 0 < meta_size <= n - 16:
            footer_start = n - footer_size
            meta = data[footer_start:n - 16]
            song_id = struct.unpack('<I', meta[0:4])[0] if len(meta) >= 4 else 0
            return {
                'type': 'musicex',
                'song_id': song_id,
                'mid': read_utf16_le(meta, 0x0C, 60),
                'filename': read_utf16_le(meta, 0x48, 68),
                'audio_len': footer_start,
                'footer_size': footer_size,
            }

    eof_magic = struct.unpack('<I', data[n - 4:])[0]
    if eof_magic == 0x67615451:  # 'QTag'
        if n >= 12:
            meta_size_be = struct.unpack('>I', data[n - 8:n - 4])[0]
            meta_end = n - 8
            meta_start = meta_end - meta_size_be
            if meta_start >= 0:
                meta = data[meta_start:meta_end]
                if b',' in meta:
                    p1 = meta.index(b',')
                    ekey = meta[:p1].decode('utf-8', 'replace')
                    rest = meta[p1 + 1:]
                    if b',' in rest:
                        p2 = rest.index(b',')
                        song_id = rest[:p2].decode('utf-8', 'replace')
                        return {'type': 'qtag', 'ekey': ekey, 'song_id': song_id,
                                'audio_len': meta_start}

    encv2 = _detect_encv2(data)
    if encv2:
        return encv2

    key_size = struct.unpack('<I', data[n - 4:])[0]
    if 0 < key_size <= 0x400 and key_size + 4 <= n:
        key_start = n - 4 - key_size
        key_bytes = data[key_start:n - 4]
        printable = sum(1 for b in key_bytes if 32 <= b < 127) / max(1, len(key_bytes))
        if printable < 0.6:
            return {'type': 'v1', 'key_size': key_size,
                    'ekey': base64.b64encode(key_bytes).decode('ascii'),
                    'audio_len': key_start}

    return {'type': 'unknown'}


# ============================================================
# 自检
# ============================================================

def _selftest():
    ok = True

    sk = simple_make_key(106, 8)
    exp = bytes([0x69, 0x56, 0x46, 0x38, 0x2b, 0x20, 0x15, 0x0b])
    print('[1] simple_make_key:', 'OK' if sk == exp else 'FAIL %s' % sk.hex())
    ok &= sk == exp

    tk = derive_tea_key(bytes([0xf1, 0xf2, 0xf3, 0xf4, 0xf5, 0xf6, 0xf7, 0xf8]))
    exp_tk = bytes([0x69, 0xf1, 0x56, 0xf2, 0x46, 0xf3, 0x38, 0xf4,
                    0x2b, 0xf5, 0x20, 0xf6, 0x15, 0xf7, 0x0b, 0xf8])
    print('[2] derive_tea_key:', 'OK' if tk == exp_tk else 'FAIL %s' % tk.hex())
    ok &= tk == exp_tk

    ekey = 'VGhpcyBpcyBHFWEh4cjZ1Vi7rJ56XeoPlqGM1sxBGPg7mt89umKclFBr9iqfmFdS'
    try:
        key = parse_ekey(ekey)
        exp_k = b'This is a test key for test purpose :D'
        got = key
        print('[3] parse_ekey:', 'OK' if got == exp_k else 'FAIL %r' % got)
        ok &= got == exp_k
    except Exception as e:
        print('[3] parse_ekey: FAIL', e)
        ok = False

    # test_map_l
    key = bytes(range(0x41, 0x51))
    c = Qmc2Map(key)
    data = bytearray(16)
    c.decrypt(0, data)
    exp_m = bytes([0x3F, 0x8A, 0xC1, 0x49, 0x3F, 0x49, 0xC1, 0x8A,
                   0x3F, 0x8A, 0xC1, 0x49, 0x3F, 0x49, 0xC1, 0x8A])
    print('[4] map_l:', 'OK' if bytes(data) == exp_m else 'FAIL %s' % bytes(data).hex())
    ok &= bytes(data) == exp_m

    # test_map_l_boundary
    data = bytearray(16)
    c.decrypt(0x7FFF - 8, data)
    exp_b = bytes([0x8A, 0x3F, 0x8A, 0xC1, 0x49, 0x3F, 0x49, 0xC1,
                   0x8A, 0x8A, 0xC1, 0x49, 0x3F, 0x49, 0xC1, 0x8A])
    print('[5] map_l_boundary:', 'OK' if bytes(data) == exp_b else 'FAIL %s' % bytes(data).hex())
    ok &= bytes(data) == exp_b

    # test_rc4_hash_base
    h = Qmc2Rc4._calc_hash_base(bytes([1, 99]))
    print('[6] rc4_hash_base:', 'OK' if h == 1 else 'FAIL %d' % h)
    ok &= h == 1
    h = Qmc2Rc4._calc_hash_base(bytes([0xff] * 16))
    print('[7] rc4_hash_base2:', 'OK' if h == 0xfc05fc01 else 'FAIL %#x' % h)
    ok &= h == 0xfc05fc01

    # test_rc4_first_segment
    rc4_key = bytes(range(255))
    c = Qmc2Rc4(rc4_key)
    data = bytearray(16)
    c.decrypt(0, data)
    exp_r = bytes([0, 50, 16, 8, 5, 3, 2, 1, 1, 1, 0, 0, 0, 0, 0, 0])
    print('[8] rc4_first_seg:', 'OK' if bytes(data) == exp_r else 'FAIL %s' % bytes(data).hex())
    ok &= bytes(data) == exp_r

    print('\nSELFTEST', 'PASS' if ok else 'FAIL')
    return ok


if __name__ == '__main__':
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == 'selftest':
        sys.exit(0 if _selftest() else 1)
    print(__doc__)
