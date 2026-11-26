# -*- coding: utf-8 -*-
"""从运行中的 QQMusic.exe 进程内存提取 authst，并调用官方 API 获取 musicex 文件的 ekey。

流程:
  1. 扫描 QQMusic.exe 可读内存，定位 JSON 凭据块中的 "authst"
  2. 从 %APPDATA%\\Tencent\\QQMusic\\QQMusicServiceConfig.ini 读取 Uin
  3. 从文件尾部解析 songmid / filename
  4. POST music.vkey.GetEVkey 获取 ekey
"""
import ctypes
import ctypes.wintypes as wt
import json
import os
import re
import sys
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import qmc_decrypt as qd


def _setup_console():
    """GBK 控制台安全：无法编码的字符替换为 ?，避免崩溃。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass

k32 = ctypes.WinDLL('kernel32', use_last_error=True)

PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_VM_READ = 0x0010
TH32CS_SNAPPROCESS = 0x0002
MEM_COMMIT = 0x1000
MEM_PRIVATE = 0x20000
MEM_IMAGE = 0x1000000
MEM_MAPPED = 0x40000
PAGE_GUARD = 0x100
PAGE_READABLE = (0x04 | 0x02 | 0x08 | 0x40 | 0x20)

API_URL = 'https://u.y.qq.com/cgi-bin/musicu.fcg'
UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36')


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ('dwSize', wt.DWORD), ('cntUsage', wt.DWORD), ('th32ProcessID', wt.DWORD),
        ('th32DefaultHeapID', ctypes.c_void_p), ('th32ModuleID', wt.DWORD),
        ('cntThreads', wt.DWORD), ('th32ParentProcessID', wt.DWORD),
        ('pcPriClassBase', wt.LONG), ('dwFlags', wt.DWORD),
        ('szExeFile', wt.WCHAR * 260),
    ]


class MBI(ctypes.Structure):
    _fields_ = [
        ('BaseAddress', ctypes.c_void_p), ('AllocationBase', ctypes.c_void_p),
        ('AllocationProtect', wt.DWORD), ('PartitionId', wt.WORD),
        ('RegionSize', ctypes.c_size_t), ('State', wt.DWORD),
        ('Protect', wt.DWORD), ('Type', wt.DWORD),
    ]


k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
k32.OpenProcess.restype = ctypes.c_void_p
k32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
k32.VirtualQueryEx.restype = ctypes.c_size_t
k32.ReadProcessMemory.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
                                  ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)]

AUTHST_RE = re.compile(rb'"authst"\s*:\s*"([A-Za-z0-9_\-]{40,})"')


def find_pid(name):
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    e = PROCESSENTRY32W()
    e.dwSize = ctypes.sizeof(PROCESSENTRY32W)
    pid = None
    if k32.Process32FirstW(snap, ctypes.byref(e)):
        while True:
            if e.szExeFile.lower() == name:
                pid = e.th32ProcessID
                break
            if not k32.Process32NextW(snap, ctypes.byref(e)):
                break
    k32.CloseHandle(snap)
    return pid


def scan_authst(pid):
    """返回 (authst, guid) —— 取 JSON 凭据块里最长的那条。"""
    h = k32.OpenProcess(PROCESS_QUERY_INFORMATION | PROCESS_VM_READ, False, pid)
    if not h:
        return None, None
    addr = 0
    best = None
    best_guid = None
    try:
        while True:
            mbi = MBI()
            if not k32.VirtualQueryEx(h, ctypes.c_void_p(addr), ctypes.byref(mbi),
                                      ctypes.sizeof(mbi)):
                break
            size = mbi.RegionSize
            if not size:
                break
            if (mbi.State == MEM_COMMIT and not (mbi.Protect & PAGE_GUARD)
                    and (mbi.Protect & PAGE_READABLE)
                    and mbi.Type in (MEM_PRIVATE, MEM_IMAGE, MEM_MAPPED)):
                off = 0
                while off < size:
                    n = min(1024 * 1024, size - off)
                    buf = ctypes.create_string_buffer(n)
                    read = ctypes.c_size_t(0)
                    if k32.ReadProcessMemory(h, ctypes.c_void_p(addr + off), buf, n,
                                             ctypes.byref(read)) and read.value:
                        data = buf.raw[:read.value]
                        for m in AUTHST_RE.finditer(data):
                            val = m.group(1).decode('ascii')
                            if best is None or len(val) > len(best):
                                best = val
                                g = re.search(rb'"guid"\s*:\s*"([A-Fa-f0-9]{16,})"',
                                              data[max(0, m.start() - 800):m.start() + 800])
                                best_guid = g.group(1).decode() if g else None
                    off += n
            addr += size
            if addr == 0:
                break
    finally:
        k32.CloseHandle(h)
    return best, best_guid


def read_uin():
    p = os.path.join(os.environ.get('APPDATA', ''),
                     'Tencent', 'QQMusic', 'QQMusicServiceConfig.ini')
    if not os.path.exists(p):
        return None
    with open(p, 'r', encoding='utf-8', errors='ignore') as f:
        for line in f:
            t = line.strip()
            for pre in ('Uin=', 'uin=', 'UIN='):
                if t.startswith(pre):
                    v = t[len(pre):].strip()
                    if v and v != '0':
                        return v
    return None


def get_credentials():
    pid = find_pid('qqmusic.exe')
    if not pid:
        raise RuntimeError('QQMusic.exe 未运行')
    authst, guid = scan_authst(pid)
    if not authst:
        raise RuntimeError('未在 QQMusic 内存中找到 authst（请确认已登录）')
    uin = read_uin()
    if not uin:
        raise RuntimeError('未从 QQMusicServiceConfig.ini 读到 Uin')
    return {'authst': authst, 'uin': uin, 'guid': guid or '10000', 'pid': pid}


def build_filename_candidates(mid, src_ext):
    """QQ 音乐 API 的 filename 候选。"""
    ext = 'flac' if src_ext in ('.mflac', '.mflac0', '.mflach') else 'ogg'
    out = []
    if ext == 'flac':
        out += ['F000%s.flac' % mid, 'F0M0%s.mflac' % mid]
    else:
        out += ['O600%s.ogg' % mid, 'O4M0%s.mgg' % mid]
    return out


def api_get_ekey(creds, filename, songmid):
    body = {
        'comm': {
            'authst': creds['authst'],
            'ct': '19',
            'cv': '1859',
            'uin': creds['uin'],
            'tme_login_type': '3',
        },
        'req': {
            'module': 'music.vkey.GetEVkey',
            'method': 'CgiGetEVkey',
            'param': {
                'filename': [filename],
                'guid': creds['guid'],
                'songmid': [songmid],
                'songtype': [1],
                'uin': creds['uin'],
                'loginflag': 1,
                'platform': '27',
                'ctx': 1,
            },
        },
    }
    req = urllib.request.Request(
        API_URL, data=json.dumps(body).encode('utf-8'),
        headers={'Content-Type': 'application/json', 'User-Agent': UA,
                 'Referer': 'https://y.qq.com/'})
    with urllib.request.urlopen(req, timeout=20) as resp:
        data = json.loads(resp.read().decode('utf-8'))
    req1 = data.get('req', {})
    if req1.get('code') not in (0, None):
        raise RuntimeError('API 顶层错误: %s' % req1)
    midinfos = (req1.get('data') or {}).get('midurlinfo') or []
    if not midinfos:
        raise RuntimeError('API 返回 midurlinfo 为空: %s' % json.dumps(data)[:300])
    info = midinfos[0]
    if info.get('result') not in (0, None):
        raise RuntimeError('API 结果码 %s' % info.get('result'))
    ekey = info.get('ekey') or ''
    if not ekey:
        raise RuntimeError('API 返回空 ekey: %s' % json.dumps(info)[:300])
    return ekey


def fetch_for_file(path, creds=None):
    with open(path, 'rb') as f:
        data = f.read()
    ft = qd.detect_footer(data)
    if ft['type'] != 'musicex':
        raise RuntimeError('不是 musicex 文件: %s' % ft['type'])
    if creds is None:
        creds = get_credentials()

    mid = ft['mid']
    src_ext = os.path.splitext(path)[1].lower()
    last_err = None
    for fn in build_filename_candidates(mid, src_ext):
        try:
            return api_get_ekey(creds, fn, mid), fn
        except Exception as e:
            last_err = e
    raise RuntimeError('所有 filename 候选都失败: %s' % last_err)


if __name__ == '__main__':
    _setup_console()
    targets = sys.argv[1:]
    creds = get_credentials()
    print('uin=%s guid=%s authst=%s...' % (creds['uin'], creds['guid'], creds['authst'][:20]))
    if not targets:
        print('请传入 musicex 文件路径')
        sys.exit(1)
    for t in targets:
        try:
            ekey, fn = fetch_for_file(t, creds)
            print('%s\n  filename=%s\n  ekey=%s' % (os.path.basename(t), fn, ekey[:60] + '...'))
        except Exception as e:
            print('%s\n  ERROR: %s' % (os.path.basename(t), e))
