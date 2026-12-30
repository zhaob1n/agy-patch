#!/usr/bin/env python3
"""agy-patch: update-proof binary patcher for agy (task-log + WAL write amplification).

Patches (all located by function NAME via Go pclntab; validated; fail-closed):
 1. (*commandOutputStreamer).update's call to publishRunningLocked -> 5x NOP
    (1.5.31 fixed the LogProgress full-rewrite upstream via delta append,
     so the former LogProgress entry no-ops are intentionally not applied)
    (stops one SQLite WAL commit per output chunk; stop()'s final publish is kept)

No ticker changes, no code caves: nothing executes outside pclntab-covered code.

Idempotent: already-patched sites are detected and skipped. Writes the file only
after ALL validations pass.
Usage: agy-patch.py <binary>
Back up first: cp agy agy.orig-$(sha256sum agy | cut -c1-16)
"""
import os, struct, sys

PATCH5 = bytes.fromhex('31c031dbc3')  # xor eax,eax; xor ebx,ebx; ret
NOP5 = b'\x90' * 5
PROLOGUES = [bytes.fromhex('4c8d6424f04d3b6610'), bytes.fromhex('493b6610')]
ENTRY_NOP_SUFFIXES = ()  # upstream fixed in 1.5.31; no-op would only kill the live task-log tail
PUBLISH_SUFFIX = '(*commandOutputStreamer).publishRunningLocked'
UPDATE_SUFFIX = '(*commandOutputStreamer).update'


def elf_sections(d):
    e_shoff = struct.unpack_from('<Q', d, 0x28)[0]
    e_shentsize, e_shnum, e_shstrndx = struct.unpack_from('<HHH', d, 0x3a)
    secs = []
    for i in range(e_shnum):
        off = e_shoff + i * e_shentsize
        name_off = struct.unpack_from('<I', d, off)[0]
        addr, foff = struct.unpack_from('<QQ', d, off + 0x10)
        size = struct.unpack_from('<Q', d, off + 0x20)[0]
        secs.append((name_off, addr, foff, size))
    str_base = secs[e_shstrndx][2]
    out = {}
    for name_off, addr, foff, size in secs:
        end = d.index(b'\x00', str_base + name_off)
        out[d[str_base + name_off:end].decode()] = (addr, foff, size)
    return out


class Pcln:
    def __init__(self, d):
        self.d = d
        for magic in (b'\xf1\xff\xff\xff', b'\xf0\xff\xff\xff', b'\xf2\xff\xff\xff'):
            idx = 0
            while True:
                j = d.find(magic + b'\x00\x00\x01\x08', idx)
                if j < 0:
                    break
                idx = j + 1
                q = lambda o: struct.unpack_from('<Q', d, j + o)[0]
                nfunc = q(8)
                if not (1000 < nfunc < 2000000 and 0 < q(32) < len(d) and 0 < q(64) < len(d)):
                    continue
                fnt, ft = j + q(32), j + q(64)
                try:
                    eoff, foff = struct.unpack_from('<II', d, ft)
                    noff = struct.unpack_from('<i', d, ft + foff + 4)[0]
                    nm = d[fnt + noff:d.index(b'\x00', fnt + noff)].decode()
                except Exception:
                    continue
                if nm and all(32 <= ord(c) < 127 for c in nm) and '/' in nm:
                    self.H, self.nfunc, self.fnt, self.ft = j, nfunc, fnt, ft
                    return
        raise SystemExit('no validated pcHeader found')

    def entries(self):
        d = self.d
        out = []
        for i in range(self.nfunc):
            eoff, foff = struct.unpack_from('<II', d, self.ft + i * 8)
            s = self.fnt + struct.unpack_from('<i', d, self.ft + foff + 4)[0]
            nm = d[s:d.index(b'\x00', s)].decode('utf-8', 'replace')
            out.append((eoff, nm))
        return out


def find_entry(d, approx_va, window=0x4000):
    """True Go prologue near functab VA, validated by a morestack jmp back to it.
    Also accepts already-patched entries (PATCH5) for idempotence."""
    cands = []
    for pat in PROLOGUES + [PATCH5]:
        i = approx_va
        while True:
            j = d.find(pat, i, approx_va + 0x400)
            if j < 0:
                break
            cands.append(j)
            i = j + 1
    for cand in sorted(set(cands)):
        for k in range(cand, min(cand + window, len(d) - 5)):
            if d[k] == 0xE9 and k + 5 + struct.unpack_from('<i', d, k + 1)[0] == cand:
                return cand
            if d[k] == 0xEB and k + 2 + struct.unpack_from('<b', d, k + 1)[0] == cand:
                return cand
    raise SystemExit(f'no validated prologue near {approx_va:#x}')


def calls_to(d, lo, hi, target):
    out = []
    for k in range(lo, hi - 5):
        if d[k] == 0xE8 and k + 5 + struct.unpack_from('<i', d, k + 1)[0] == target:
            out.append(k)
    return out


def main():
    path = sys.argv[1]
    d = bytearray(open(path, 'rb').read())
    secs = elf_sections(d)
    text_va, text_off, text_size = secs['.text']
    pcln = Pcln(d)
    ents = pcln.entries()
    vas = sorted(text_va + e for e, _ in ents)

    def approx_of(suffix):
        hits = [(text_va + e, nm) for e, nm in ents if nm.endswith(suffix)]
        if len(hits) != 1:
            raise SystemExit(f'{suffix}: expected 1 hit, got {len(hits)}')
        return hits[0]

    def next_approx(va):
        nxt = [v for v in vas if v > va]
        return min(nxt) if nxt else text_va + text_size

    edits = []  # (fileoff, bytes, desc)

    # --- 1+2: LogProgress entry no-ops ---
    for suf in ENTRY_NOP_SUFFIXES:
        va, nm = approx_of(suf)
        entry = find_entry(d, va)
        foff = entry - text_va + text_off
        cur = bytes(d[foff:foff + 5])
        if cur == PATCH5:
            print(f'ALREADY entry-nop {nm} @{entry:#x}')
        elif any(bytes(d[foff:foff + len(p)]) == p for p in PROLOGUES):
            edits.append((foff, PATCH5, f'entry-nop {nm}'))
            print(f'PATCH entry-nop {nm} entry@{entry:#x} old={cur.hex()}')
        else:
            raise SystemExit(f'prologue guard failed {nm} @{entry:#x}: {cur.hex()}')

    # --- 3: NOP update -> publishRunningLocked (keeps stop()'s final publish) ---
    pub_va, pub_nm = approx_of(PUBLISH_SUFFIX)
    pub_body = find_entry(d, pub_va)
    upd_va, upd_nm = approx_of(UPDATE_SUFFIX)
    upd_end = next_approx(upd_va)
    sites = calls_to(d, upd_va, upd_end, pub_body)
    if not sites:
        # already patched: exactly one 5x NOP run must exist inside update
        runs, k = [], upd_va
        while True:
            j = d.find(NOP5, k, upd_end)
            if j < 0:
                break
            runs.append(j)
            k = j + 1
        if len(runs) == 1:
            print(f'ALREADY update->publish NOP @{runs[0]:#x}')
        else:
            raise SystemExit(f'update->publish: no call and {len(runs)} NOP runs (ambiguous)')
    elif len(sites) != 1:
        raise SystemExit(f'update->publishRunningLocked callsites={len(sites)} != 1')
    else:
        site = sites[0]
        foff = site - text_va + text_off
        cur = bytes(d[foff:foff + 5])
        if cur[0] == 0xE8 and site + 5 + struct.unpack_from('<i', cur, 1)[0] == pub_body:
            edits.append((foff, NOP5, 'update->publish NOP'))
            print(f'PATCH update->publish NOP @{site:#x} old={cur.hex()}')
        else:
            raise SystemExit(f'call-site guard failed @{site:#x}: {cur.hex()}')

    if edits:
        # atomic replace via temp file (works while agy is running: ETXTBSY-safe)
        for foff, bs, desc in edits:
            d[foff:foff + len(bs)] = bs
            print(f'  apply {desc} @{foff:#x} len={len(bs)}')
        tmp = path + '.tmp-patch'
        with open(tmp, 'wb') as f:
            f.write(d)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(tmp, os.stat(path).st_mode & 0o7777)
        os.replace(tmp, path)
    print(f'done ({len(edits)} edits)')


if __name__ == '__main__':
    main()
