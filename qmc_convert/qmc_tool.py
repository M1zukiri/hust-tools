# -*- coding: utf-8 -*-
"""QMC 批量脱壳工具 —— QQ 音乐 .mflac / .mgg 转 FLAC / OGG。

用法:
    python qmc_tool.py <输入路径> [-o 输出目录] [选项]

选项:
    --jobs N        离线解密的并行进程数（默认 4）
    --overwrite     覆盖已存在的输出
    --dry-run       只检测不写文件
    --no-fetch      禁用 musicex 的 ekey 自动获取（只做纯离线解密）
    --ekey B64      手动指定单个 ekey（作用于所有 musicex 文件）
    --ekey-file F   每行 "mid<TAB>ekey" 的映射文件
    --info          仅打印文件格式信息

支持的输入:
    QMC1 : .qmc0 .qmc2 .qmc3 .qmcflac .qmcogg          -> 离线
    QMC2 : .mflac .mflac0 .mflach .mgg .mgg0 .mgg1 .mggl
            尾部 EncV2 / QTag / V1                      -> 离线
            尾部 musicex（QQ音乐 >= 19.57）             -> 需 ekey（API/手动）
"""
import argparse
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qmc_decrypt as qd
import ekey_fetch as ef


def _setup_console():
    """GBK 控制台安全：文件名含日文等 GBK 不可编码字符时替换为 ?，避免崩溃。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass


SUPPORTED_EXT = {
    '.mflac', '.mflac0', '.mflach',
    '.mgg', '.mgg0', '.mgg1', '.mggl',
    '.qmcflac', '.qmcogg', '.qmc0', '.qmc2', '.qmc3',
}
QMC1_EXT = {'.qmcflac', '.qmcogg', '.qmc0', '.qmc2', '.qmc3'}


def magic_ext(head):
    if head.startswith(b'fLaC'):
        return 'flac'
    if head.startswith(b'OggS'):
        return 'ogg'
    if head.startswith(b'ID3'):
        return 'mp3'
    if len(head) >= 2 and head[0] == 0xFF and (head[1] & 0xE0) == 0xE0:
        return 'mp3'
    if head.startswith(b'RIFF'):
        return 'wav'
    return None


def collect(path):
    if os.path.isfile(path):
        return [path]
    out = []
    for dp, dn, fn in os.walk(path):
        for name in fn:
            if os.path.splitext(name)[1].lower() in SUPPORTED_EXT:
                out.append(os.path.join(dp, name))
    return sorted(out)


def probe(path):
    """只读尾部，快速判断格式类型（避免整文件读取）。"""
    size = os.path.getsize(path)
    with open(path, 'rb') as f:
        n = min(65536, size)
        f.seek(size - n)
        tail = f.read()

    if tail[-8:] == b'musicex\x00':
        footer_size = int.from_bytes(tail[-16:-12], 'little')
        meta = tail[-footer_size:-16]
        return {
            'type': 'musicex',
            'mid': qd.read_utf16_le(meta, 0x0C, 60),
            'filename': qd.read_utf16_le(meta, 0x48, 68),
            'song_id': int.from_bytes(meta[0:4], 'little'),
            'audio_len': size - footer_size,
        }

    if len(tail) >= 8 and tail[-4:] == b'QTag':
        meta_size_be = int.from_bytes(tail[-8:-4], 'big')
        meta = tail[-(meta_size_be + 8):-8]
        if b',' in meta:
            p1 = meta.index(b',')
            rest = meta[p1 + 1:]
            if b',' in rest:
                return {'type': 'qtag', 'ekey': meta[:p1].decode(),
                        'song_id': rest[:rest.index(b',')].decode(),
                        'audio_len': size - meta_size_be - 8}

    sz = int.from_bytes(tail[-4:], 'little')
    if 0 < sz < size and len(tail) >= sz + 4 and tail[-5] == 0:
        b64len = sz - 1
        blob = tail[-(b64len + 5):-5]
        chars = set(b'ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/=')
        if blob and all(c in chars for c in blob):
            import base64 as _b64
            try:
                dec = _b64.b64decode(blob, validate=True)
                if dec.startswith(b'QQMusic EncV2,Key:'):
                    return {'type': 'encv2', 'ekey': blob.decode('ascii'),
                            'audio_len': size - b64len - 5}
            except Exception:
                pass

    if 0 < sz <= 0x400 and sz + 4 <= size:
        key_start = size - 4 - sz
        if len(tail) >= sz + 4:
            key_bytes = tail[-(sz + 4):-4]
            printable = sum(1 for b in key_bytes if 32 <= b < 127) / max(1, len(key_bytes))
            if printable < 0.6:
                import base64 as _b64
                return {'type': 'v1', 'ekey': _b64.b64encode(key_bytes).decode('ascii'),
                        'audio_len': key_start}

    return {'type': 'unknown'}


def decrypt_offline(path, out_dir, ekey=None, overwrite=False, dry_run=False):
    with open(path, 'rb') as f:
        data = f.read()
    ext = os.path.splitext(path)[1].lower()
    base = os.path.splitext(os.path.basename(path))[0]

    if ext in QMC1_EXT:
        out_bytes = qd.decrypt_qmc1(data)
        footer = 'qmc1'
    else:
        ft = qd.detect_footer(data)
        footer = ft['type']
        if footer == 'musicex':
            raise RuntimeError('musicex 需要 ekey')
        audio_len = ft.get('audio_len', len(data))
        use_ekey = ekey or ft.get('ekey')
        if not use_ekey:
            raise RuntimeError('无法获得 ekey (footer=%s)' % footer)
        crypto, key = qd.make_crypto(use_ekey)
        buf = bytearray(data[:audio_len])
        crypto.decrypt(0, buf)
        out_bytes = bytes(buf)

    real_ext = magic_ext(out_bytes[:16])
    if not real_ext:
        raise RuntimeError('解密后头部非法: %s' % out_bytes[:8].hex())
    dst = os.path.join(out_dir, base + '.' + real_ext)
    if not dry_run:
        if os.path.exists(dst) and not overwrite:
            return {'ok': True, 'out': dst, 'skipped': True, 'footer': footer}
        with open(dst, 'wb') as f:
            f.write(out_bytes)
    return {'ok': True, 'out': dst, 'footer': footer, 'bytes': len(out_bytes)}


def main():
    _setup_console()
    ap = argparse.ArgumentParser(description='QQ 音乐私有音频批量脱壳工具')
    ap.add_argument('input')
    ap.add_argument('-o', '--out')
    ap.add_argument('--jobs', type=int, default=4)
    ap.add_argument('--overwrite', action='store_true')
    ap.add_argument('--dry-run', action='store_true')
    ap.add_argument('--no-fetch', action='store_true')
    ap.add_argument('--ekey')
    ap.add_argument('--ekey-file')
    ap.add_argument('--info', action='store_true')
    args = ap.parse_args()

    files = collect(args.input)
    if not files:
        print('没有找到可处理的文件')
        return 1

    out_dir = args.out or (os.path.dirname(files[0]) if os.path.isfile(args.input)
                           else args.input)
    if not args.info and not args.dry_run:
        os.makedirs(out_dir, exist_ok=True)

    ekey_map = {}
    if args.ekey_file:
        with open(args.ekey_file, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if line and '\t' in line:
                    mid, k = line.split('\t', 1)
                    ekey_map[mid.strip()] = k.strip()

    # 分类
    buckets = {'qmc1': [], 'offline': [], 'musicex': [], 'unknown': []}
    for p in files:
        ext = os.path.splitext(p)[1].lower()
        if ext in QMC1_EXT:
            buckets['qmc1'].append(p)
            continue
        try:
            ft = probe(p)
            t = ft['type']
        except Exception:
            t = 'unknown'
        if t in ('encv2', 'qtag', 'v1'):
            buckets['offline'].append(p)
        elif t == 'musicex':
            buckets['musicex'].append(p)
        else:
            buckets['unknown'].append(p)

    print('输入 %d 个文件 -> QMC1:%d 离线QMC2:%d musicex:%d 未识别:%d' % (
        len(files), len(buckets['qmc1']), len(buckets['offline']),
        len(buckets['musicex']), len(buckets['unknown'])))

    if args.info:
        for p in files:
            ft = probe(p)
            extra = ft.get('mid') or ft.get('ekey', '')[:16]
            print('%-60s %-10s %s' % (os.path.basename(p), ft['type'], extra))
        return 0

    t0 = time.time()
    results = []
    fail = 0

    # --- 离线部分（可并行） ---
    offline = buckets['qmc1'] + buckets['offline']
    if offline:
        if args.jobs > 1:
            from concurrent.futures import ProcessPoolExecutor, as_completed
            with ProcessPoolExecutor(max_workers=args.jobs) as ex:
                futs = {ex.submit(_worker_offline, (p, out_dir, args.ekey,
                                                   args.overwrite, args.dry_run)): p
                        for p in offline}
                for fut in as_completed(futs):
                    r = fut.result()
                    results.append(r)
                    if not r.get('ok'):
                        fail += 1
        else:
            for p in offline:
                r = _worker_offline((p, out_dir, args.ekey, args.overwrite, args.dry_run))
                results.append(r)
                if not r.get('ok'):
                    fail += 1
        done = sum(1 for r in results if r.get('ok'))
        print('离线解密完成: %d/%d' % (done, len(offline)))

    # --- musicex 部分（串行，需 API/内存） ---
    if buckets['musicex']:
        if args.no_fetch and not args.ekey and not ekey_map:
            print('musicex 共 %d 个：已禁用 ekey 获取且未提供 ekey，跳过' % len(buckets['musicex']))
        else:
            creds = None
            cache = dict(ekey_map)
            ok = skip = 0
            for i, p in enumerate(buckets['musicex'], 1):
                try:
                    with open(p, 'rb') as f:
                        data = f.read()
                    ft = qd.detect_footer(data)
                    mid = ft['mid']
                    ekey = args.ekey or cache.get(mid)
                    if not ekey:
                        if args.no_fetch:
                            raise RuntimeError('需要 ekey（已禁用自动获取）')
                        if creds is None:
                            creds = ef.get_credentials()
                        candidates = ([ft['filename']] if ft.get('filename') else [])
                        candidates += ef.build_filename_candidates(
                            mid, os.path.splitext(p)[1].lower())
                        err = None
                        for fn in candidates:
                            try:
                                ekey = ef.api_get_ekey(creds, fn, mid)
                                break
                            except Exception as e:
                                err = e
                        if not ekey:
                            raise RuntimeError('API 失败: %s' % err)
                        cache[mid] = ekey
                        time.sleep(0.1)

                    crypto, key = qd.make_crypto(ekey.strip())
                    buf = bytearray(data[:ft['audio_len']])
                    crypto.decrypt(0, buf)
                    real_ext = magic_ext(bytes(buf[:16]))
                    if not real_ext:
                        raise RuntimeError('解密后头部非法')
                    base = os.path.splitext(os.path.basename(p))[0]
                    dst = os.path.join(out_dir, base + '.' + real_ext)
                    if os.path.exists(dst) and not args.overwrite:
                        skip += 1
                        status = 'SKIP'
                    elif args.dry_run:
                        status = 'DRY'
                    else:
                        with open(dst, 'wb') as f:
                            f.write(buf)
                        ok += 1
                        status = 'OK'
                    results.append({'ok': True, 'footer': 'musicex', 'out': dst})
                    print('[%d/%d] %s %s' % (i, len(buckets['musicex']), status,
                                             os.path.basename(p)))
                except Exception as e:
                    fail += 1
                    results.append({'ok': False, 'footer': 'musicex', 'err': str(e)})
                    print('[%d/%d] FAIL %s : %s' % (i, len(buckets['musicex']),
                                                     os.path.basename(p), e))
            print('musicex 完成: 新写入 %d, 跳过 %d' % (ok, skip))

    total_ok = sum(1 for r in results if r.get('ok'))
    print('\n===== 汇总 =====')
    print('文件总数 %d，成功 %d，失败 %d，用时 %.1fs' % (
        len(files), total_ok, fail, time.time() - t0))
    return 0 if fail == 0 else 2


def _worker_offline(task):
    path, out_dir, ekey, overwrite, dry_run = task
    try:
        r = decrypt_offline(path, out_dir, ekey, overwrite, dry_run)
        r['src'] = path
        return r
    except Exception as e:
        return {'ok': False, 'src': path, 'err': str(e)}


if __name__ == '__main__':
    sys.exit(main())
