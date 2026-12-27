// SPDX-License-Identifier: GPL-3.0-or-later
//! Core Clarion QY8 (X08-03-00) binary primitives, coordinate encoding,
//! parallel zlib framing, letter tries, and spatial ladder lookup.

use anyhow::{bail, Context, Result};
use flate2::read::ZlibDecoder;
use flate2::write::ZlibEncoder;
use flate2::{Compress, Compression, FlushCompress, Status};
use rayon::prelude::*;
use rstar::{RTree, RTreeObject, PointDistance, AABB};
use std::io::{Read, Write};

pub const ALIGN: usize = 0x100;
pub const BLK: usize = 0x10000;
pub const L1_MASK: u16 = 0xFF80;
pub const L2_MASK: u16 = 0xFFF0;

pub const PT_BBOX_DEFAULT: (f64, f64, f64, f64) = (-9.6, 36.9, -6.1, 42.2);

#[inline]
pub fn u16be(d: &[u8], off: usize) -> u16 {
    u16::from_be_bytes([d[off], d[off + 1]])
}

#[inline]
pub fn u32be(d: &[u8], off: usize) -> u32 {
    u32::from_be_bytes([d[off], d[off + 1], d[off + 2], d[off + 3]])
}

#[inline]
pub fn u32le(d: &[u8], off: usize) -> u32 {
    u32::from_le_bytes([d[off], d[off + 1], d[off + 2], d[off + 3]])
}

#[inline]
pub fn f64le(d: &[u8], off: usize) -> f64 {
    f64::from_le_bytes(d[off..off + 8].try_into().unwrap())
}

#[inline]
pub fn f64be(d: &[u8], off: usize) -> f64 {
    f64::from_be_bytes(d[off..off + 8].try_into().unwrap())
}

#[inline]
pub fn put_u16be(d: &mut [u8], off: usize, v: u16) {
    d[off..off + 2].copy_from_slice(&v.to_be_bytes());
}

#[inline]
pub fn put_u32be(d: &mut [u8], off: usize, v: u32) {
    d[off..off + 4].copy_from_slice(&v.to_be_bytes());
}

#[inline]
pub fn addr(off: usize) -> Result<u32> {
    if off % ALIGN != 0 {
        bail!("offset {:#x} is not 0x100-aligned", off);
    }
    Ok((((off / 0x800) << 8) | ((off % 0x800) / ALIGN)) as u32)
}

#[inline]
pub fn unaddr(a: u32) -> usize {
    ((a >> 8) as usize) * 0x800 + ((a & 0xFF) as usize) * ALIGN
}

pub fn pad_align(buf: &mut Vec<u8>, align: usize) {
    let rem = buf.len() % align;
    if rem != 0 {
        buf.resize(buf.len() + (align - rem), 0);
    }
}

pub fn even_bytes(b: &[u8]) -> Vec<u8> {
    let mut out = b.to_vec();
    if out.len() % 2 != 0 {
        out.push(0);
    }
    out
}

pub fn strip_pad(raw: &[u8]) -> Vec<u8> {
    if raw.last() == Some(&0) {
        let mut end = raw.len();
        while end > 0 && raw[end - 1] == 0 {
            end -= 1;
        }
        if end % 2 == 1 {
            return raw[..raw.len() - 1].to_vec();
        }
    }
    raw.to_vec()
}

pub fn zlib_compress(data: &[u8]) -> Vec<u8> {
    let mut enc = ZlibEncoder::new(Vec::new(), Compression::default());
    enc.write_all(data).expect("zlib write");
    enc.finish().expect("zlib finish")
}

/// Compress with a 13-bit (8 KiB) zlib window (`0x58 0x85` header), padded to even length.
/// Matches `osm2clarion/tools/bg_encode.py` (`ZWBITS = 13`) and `clarion_format.X08_03.deflate`.
pub fn zlib_compress_w13(data: &[u8]) -> Vec<u8> {
    let mut comp = Compress::new_with_window_bits(Compression::default(), true, 13);
    let mut out = Vec::with_capacity((data.len() / 2).max(64));
    let mut buf = [0u8; 4096];
    let mut pos = 0usize;
    loop {
        let before_in = comp.total_in();
        let before_out = comp.total_out();
        let flush = if pos >= data.len() {
            FlushCompress::Finish
        } else {
            FlushCompress::None
        };
        let status = comp
            .compress(&data[pos..], &mut buf, flush)
            .expect("zlib w13 compress");
        let consumed = (comp.total_in() - before_in) as usize;
        let produced = (comp.total_out() - before_out) as usize;
        pos += consumed;
        if produced > 0 {
            out.extend_from_slice(&buf[..produced]);
        }
        match status {
            Status::StreamEnd => break,
            Status::Ok | Status::BufError => {
                if consumed == 0 && produced == 0 {
                    break;
                }
            }
        }
    }
    if out.len() % 2 != 0 {
        out.push(0);
    }
    out
}

/// Compress with a 15-bit (32 KiB) zlib window (`0x78 0x9c` header), padded to 4-byte alignment.
/// Matches `clarion_format.X08_02.deflate` (QY7).
pub fn zlib_compress_w15_pad4(data: &[u8]) -> Vec<u8> {
    let mut comp = Compress::new_with_window_bits(Compression::default(), true, 15);
    let mut out = Vec::with_capacity((data.len() / 2).max(64));
    let mut buf = [0u8; 4096];
    let mut pos = 0usize;
    loop {
        let before_in = comp.total_in();
        let before_out = comp.total_out();
        let flush = if pos >= data.len() {
            FlushCompress::Finish
        } else {
            FlushCompress::None
        };
        let status = comp
            .compress(&data[pos..], &mut buf, flush)
            .expect("zlib w15 compress");
        let consumed = (comp.total_in() - before_in) as usize;
        let produced = (comp.total_out() - before_out) as usize;
        pos += consumed;
        if produced > 0 {
            out.extend_from_slice(&buf[..produced]);
        }
        match status {
            Status::StreamEnd => break,
            Status::Ok | Status::BufError => {
                if consumed == 0 && produced == 0 {
                    break;
                }
            }
        }
    }
    while out.len() % 4 != 0 {
        out.push(0);
    }
    out
}

pub fn zlib_decompress(data: &[u8]) -> Result<Vec<u8>> {
    let mut dec = ZlibDecoder::new(data);
    let mut out = Vec::new();
    dec.read_to_end(&mut out).context("zlib decompress failed")?;
    Ok(out)
}

/// Encode `(lat, lon)` into Clarion level-1 `(lat_w, lon_w, x, y)`.
/// Matches `osm2clarion/tools/addre_io.parcel_point` + `clarion_bg.parcel_code(1, ...)`
/// exact bit layout (including the `0x0c` level-1 nibble marker).
pub fn parcel_point(lat: f64, lon: f64) -> (u16, u16, u16, u16) {
    let fy = lat * 48.0;
    let fx = (lon + 924.0) * 32.0;
    let row = fy.floor() as i64;
    let col = fx.floor() as i64;
    let big_r = (row >> 6) as u32;
    let big_c = (col >> 6) as u32;
    let r6 = (row & 0x3F) as u32;
    let c6 = (col & 0x3F) as u32;
    let lo0 = ((r6 >> 2) << 4) | 0x0C | (r6 & 3);
    let lo1 = ((c6 >> 2) << 4) | 0x0C | (c6 & 3);
    let lat_w = ((((big_c >> 8) << 7) | big_r) << 8 | lo0) as u16;
    let lon_w = (((big_c & 0xFF) << 8) | lo1) as u16;
    let y = (((fy - row as f64) * 2048.0) as i64).clamp(0, 2047) as u16;
    let x = (((fx - col as f64) * 2048.0) as i64).clamp(0, 2047) as u16;
    (lat_w, lon_w, x, y)
}

/// Decode Clarion level-1 `(lat_w, lon_w, x, y)` to `(lat, lon)`.
pub fn parcel_latlon(lat_w: u16, lon_w: u16, x: u16, y: u16) -> (f64, f64) {
    let big_r = ((lat_w >> 8) & 0x7F) as i64;
    let big_c = (((lat_w >> 15) as i64) << 8) | ((lon_w >> 8) as i64);
    let lo0 = (lat_w & 0xFF) as i64;
    let lo1 = (lon_w & 0xFF) as i64;
    let row = big_r * 64 + (((lo0 >> 4) << 2) | (lo0 & 3));
    let col = big_c * 64 + (((lo1 >> 4) << 2) | (lo1 & 3));
    let lat = (row as f64 + (y & 0x7FF) as f64 / 2048.0) / 48.0;
    let lon = (col as f64 + (x & 0x7FF) as f64 / 2048.0) / 32.0 - 924.0;
    (lat, lon)
}

/// Inverse of `clarion_bg.parcel_code(1, row, col)` — returns `None` for sub-parcel codes.
pub fn code_rc(lat_w: u16, lon_w: u16) -> Option<(i64, i64)> {
    if (lat_w & 0x0C) != 0x0C || (lon_w & 0x0C) != 0x0C {
        return None;
    }
    let big_r = ((lat_w >> 8) & 0x7F) as i64;
    let big_c = (((lat_w >> 15) as i64) << 8) | ((lon_w >> 8) as i64);
    let lo0 = (lat_w & 0xFF) as i64;
    let lo1 = (lon_w & 0xFF) as i64;
    let row = big_r * 64 + (((lo0 >> 4) << 2) | (lo0 & 3));
    let col = big_c * 64 + (((lo1 >> 4) << 2) | (lo1 & 3));
    Some((row, col))
}

/// Re-encode level-1 `(row, col)` into `(lat_w, lon_w)`.
pub fn parcel_code_l1(row: i64, col: i64) -> (u16, u16) {
    let big_r = (row >> 6) as u32;
    let big_c = (col >> 6) as u32;
    let r6 = (row & 0x3F) as u32;
    let c6 = (col & 0x3F) as u32;
    let lo0 = ((r6 >> 2) << 4) | 0x0C | (r6 & 3);
    let lo1 = ((c6 >> 2) << 4) | 0x0C | (c6 & 3);
    let lat_w = ((((big_c >> 8) << 7) | big_r) << 8 | lo0) as u16;
    let lon_w = (((big_c & 0xFF) << 8) | lo1) as u16;
    (lat_w, lon_w)
}

#[inline]
pub fn parcel_metres(lat: f64) -> (f64, f64) {
    let my = (111_320.0 / 48.0) / 2048.0;
    let mx = (111_320.0 * lat.to_radians().cos() / 32.0) / 2048.0;
    (mx, my)
}

#[inline]
pub fn dist_m(lat1: f64, lon1: f64, lat2: f64, lon2: f64) -> f64 {
    let k = ((lat1 + lat2) * 0.5).to_radians().cos();
    111_320.0 * ((lat1 - lat2).powi(2) + ((lon1 - lon2) * k).powi(2)).sqrt()
}

pub fn wrap_cmp(plain: &[u8]) -> (Vec<u8>, Vec<u8>) {
    let chunks: Vec<&[u8]> = if plain.is_empty() {
        vec![&[]]
    } else {
        plain.chunks(BLK).collect()
    };
    let blocks: Vec<Vec<u8>> = chunks.par_iter().map(|c| zlib_compress(c)).collect();
    let mut cmp_bytes = Vec::with_capacity(blocks.iter().map(|b| b.len()).sum());
    let mut offs = Vec::with_capacity(blocks.len());
    for blk in &blocks {
        offs.push(cmp_bytes.len() as u32);
        cmp_bytes.extend_from_slice(blk);
    }
    let mut ind_bytes = Vec::with_capacity(16 + 4 * offs.len());
    ind_bytes.extend_from_slice(&(plain.len() as u32).to_le_bytes());
    ind_bytes.extend_from_slice(&(cmp_bytes.len() as u32).to_le_bytes());
    ind_bytes.extend_from_slice(&(blocks.len() as u32).to_le_bytes());
    ind_bytes.extend_from_slice(&(BLK as u32).to_le_bytes());
    for o in offs {
        ind_bytes.extend_from_slice(&o.to_le_bytes());
    }
    (cmp_bytes, ind_bytes)
}

pub fn unwrap_cmp(cmp_bytes: &[u8], ind_bytes: &[u8]) -> Result<Vec<u8>> {
    if ind_bytes.len() < 16 {
        bail!("ind file too short: {} B", ind_bytes.len());
    }
    let plain_len = u32le(ind_bytes, 0) as usize;
    let n_blocks = u32le(ind_bytes, 8) as usize;
    if ind_bytes.len() < 16 + 4 * n_blocks {
        bail!("ind table truncated");
    }
    let mut offs = Vec::with_capacity(n_blocks + 1);
    for i in 0..n_blocks {
        offs.push(u32le(ind_bytes, 16 + 4 * i) as usize);
    }
    offs.push(cmp_bytes.len());
    let parts: Result<Vec<Vec<u8>>> = (0..n_blocks)
        .into_par_iter()
        .map(|i| zlib_decompress(&cmp_bytes[offs[i]..offs[i + 1]]))
        .collect();
    let parts = parts?;
    let mut out = Vec::with_capacity(plain_len);
    for p in parts {
        out.extend_from_slice(&p);
    }
    if out.len() != plain_len {
        bail!("cmp unwrap size mismatch: {} != {}", out.len(), plain_len);
    }
    Ok(out)
}

pub fn pack_frame(recs: &[Vec<u8>], per: usize) -> (Vec<u8>, Vec<(u32, u32, u32)>) {
    if recs.is_empty() {
        return (Vec::new(), Vec::new());
    }
    let chunks: Vec<&[Vec<u8>]> = recs.chunks(per).collect();
    let compressed: Vec<(Vec<u8>, usize)> = chunks
        .par_iter()
        .map(|ch| {
            let mut plain = Vec::with_capacity(ch.iter().map(|r| r.len()).sum());
            for r in *ch {
                plain.extend_from_slice(r);
            }
            let ulen = plain.len();
            let mut c = zlib_compress(&plain);
            let rem = c.len() % 4;
            if rem != 0 {
                c.resize(c.len() + (4 - rem), 0);
            }
            (c, ulen)
        })
        .collect();
    let mut blob = Vec::with_capacity(compressed.iter().map(|(c, _)| c.len()).sum());
    let mut blocks = Vec::with_capacity(compressed.len());
    let mut st: u32 = 0;
    for (c, ulen) in compressed {
        let cw = (c.len() / 2) as u32;
        let uw = (ulen / 2) as u32;
        blocks.push((st, cw, uw));
        blob.extend_from_slice(&c);
        st += cw;
    }
    (blob, blocks)
}

pub fn tail_table(blocks: &[(u32, u32, u32)], per: u16) -> Vec<u8> {
    let mut buf = vec![0u8; 4 + 12 * blocks.len() + 4];
    put_u16be(&mut buf, 0, per);
    for (idx, &(st, cw, uw)) in blocks.iter().enumerate() {
        let o = 4 + 12 * idx;
        put_u32be(&mut buf, o, st);
        put_u32be(&mut buf, o + 4, cw);
        put_u32be(&mut buf, o + 8, uw);
    }
    buf
}

pub fn split_len_records(raw: &[u8], mask: u16) -> Vec<Vec<u8>> {
    let mut out = Vec::new();
    let mut pos = 0;
    while pos + 2 <= raw.len() {
        let w0 = u16be(raw, pos);
        let n = ((w0 & mask) as usize) * 2;
        if n == 0 || pos + n > raw.len() {
            break;
        }
        out.push(raw[pos..pos + n].to_vec());
        pos += n;
    }
    out
}

pub fn read_frame_blocks(raw: &[u8], base: usize, tail: usize) -> Result<Vec<Vec<u8>>> {
    let mut out = Vec::new();
    let mut o = tail + 4;
    let mut end = 0u32;
    while o + 12 <= raw.len() {
        let st = u32be(raw, o);
        let cw = u32be(raw, o + 4);
        if cw == 0 || st != end {
            break;
        }
        let s = base + 2 * (st as usize);
        let e = s + 2 * (cw as usize);
        let dec = zlib_decompress(&raw[s..e])
            .with_context(|| format!("frame block at {:#x}..{:#x}", s, e))?;
        out.extend_from_slice(&dec);
        end = st + cw;
        o += 12;
    }
    Ok(split_len_records(&out, 0x7FF))
}

struct TrieNodeMeta {
    entries: Vec<(Vec<u8>, Option<usize>, usize, usize)>, // (ch, child_id, idx, cnt)
    own_first: usize,
    own_cnt: usize,
    is_root: bool,
}

/// Build Clarion big-endian letter trie from `(key, first_idx, count)`.
pub fn build_trie(keys: &[(Vec<u8>, usize, usize)], cr: usize, kw: usize, recw: usize) -> (Vec<u8>, u16) {
    let cnt_len = cr - 8 - kw;
    let mut sorted: Vec<&(Vec<u8>, usize, usize)> = keys.iter().collect();
    sorted.sort_by(|a, b| a.0.cmp(&b.0));

    let mut nodes: Vec<TrieNodeMeta> = Vec::new();

    fn add_sub(
        items: &[&(Vec<u8>, usize, usize)],
        depth: usize,
        is_root: bool,
        kw: usize,
        nodes: &mut Vec<TrieNodeMeta>,
    ) -> usize {
        let mut own_first = 0usize;
        let mut own_cnt = 0usize;
        let mut i = 0usize;
        // `items` is already sorted lexicographically by key.
        while i < items.len() && items[i].0.len() == depth {
            own_first = items[i].1;
            own_cnt = items[i].2;
            i += 1;
        }
        let nid = nodes.len();
        nodes.push(TrieNodeMeta {
            entries: Vec::new(),
            own_first,
            own_cnt,
            is_root,
        });
        let mut entries = Vec::new();
        while i < items.len() {
            let ch = &items[i].0[depth..depth + kw];
            let start = i;
            i += 1;
            while i < items.len() && &items[i].0[depth..depth + kw] == ch {
                i += 1;
            }
            let sub = &items[start..i];
            if sub.len() == 1 && sub[0].0.len() == depth + kw {
                entries.push((ch.to_vec(), None, sub[0].1, sub[0].2));
            } else {
                let cid = add_sub(sub, depth + kw, false, kw, nodes);
                entries.push((ch.to_vec(), Some(cid), 0, 0));
            }
        }
        nodes[nid].entries = entries;
        nid
    }

    add_sub(&sorted, 0, true, kw, &mut nodes);

    let mut offsets = vec![0usize; nodes.len()];
    let mut sizes = vec![0usize; nodes.len()];
    let mut pos = 0usize;
    for (i, nd) in nodes.iter().enumerate() {
        offsets[i] = pos;
        let sz = (nd.entries.len() + 1) * cr;
        sizes[i] = sz;
        pos += sz;
    }

    let mut out = Vec::with_capacity(pos);
    let ff_kw = vec![0xFFu8; kw];
    let enc_entry = |out: &mut Vec<u8>, ptr: u32, sz_w: u16, ch: &[u8], cnt: usize| {
        out.extend_from_slice(&ptr.to_be_bytes());
        out.extend_from_slice(&sz_w.to_be_bytes());
        out.extend_from_slice(&[0u8, 0u8]);
        out.extend_from_slice(ch);
        let cnt_be = (cnt as u64).to_be_bytes();
        out.extend_from_slice(&cnt_be[8 - cnt_len..8]);
    };

    for nd in &nodes {
        for (ch, cid_opt, idx, cnt) in &nd.entries {
            match cid_opt {
                None => enc_entry(&mut out, (*idx * recw) as u32, 0, ch, *cnt),
                Some(cid) => enc_entry(&mut out, (offsets[*cid] / 2) as u32, (sizes[*cid] / 2) as u16, ch, 0),
            }
        }
        if nd.is_root {
            enc_entry(&mut out, 0, 0, &ff_kw, 0);
        } else {
            enc_entry(&mut out, (nd.own_first * recw) as u32, 0, &ff_kw, nd.own_cnt);
        }
    }
    (out, (sizes[0] / 2) as u16)
}

/// Walk Clarion big-endian letter trie returning sorted `(key, first_idx, count)`.
pub fn walk_trie(d: &[u8], base: usize, cr: usize, kw: usize, recw: usize) -> Vec<(Vec<u8>, usize, usize)> {
    let cnt_len = cr - 8 - kw;
    let ff_kw = vec![0xFFu8; kw];

    let read_cnt = |o: usize| -> usize {
        let mut buf = [0u8; 8];
        buf[8 - cnt_len..8].copy_from_slice(&d[o + 8 + kw..o + cr]);
        u64::from_be_bytes(buf) as usize
    };
    let crec = |o: usize| -> (u32, u16, Vec<u8>, usize) {
        (
            u32be(d, o),
            u16be(d, o + 4),
            d[o + 8..o + 8 + kw].to_vec(),
            read_cnt(o),
        )
    };

    let mut stack = Vec::new();
    let mut o = base;
    while d[o + 8..o + 8 + kw] != ff_kw[..] {
        stack.push((crec(o), Vec::<u8>::new()));
        o += cr;
    }

    let mut keys = Vec::new();
    while let Some(((ptr, sz_w, ch, cnt), mut pfx)) = stack.pop() {
        pfx.extend_from_slice(&ch);
        if sz_w == 0 {
            keys.push((pfx, (ptr as usize) / recw, cnt));
            continue;
        }
        let fo = base + (ptr as usize) * 2;
        let n = (sz_w as usize) * 2 / cr - 1;
        let own_cnt = read_cnt(fo + n * cr);
        if own_cnt > 0 {
            keys.push((pfx.clone(), (u32be(d, fo + n * cr) as usize) / recw, own_cnt));
        }
        for i in 0..n {
            stack.push((crec(fo + i * cr), pfx.clone()));
        }
    }
    keys.sort_by(|a, b| a.0.cmp(&b.0));
    keys
}

#[derive(Clone)]
struct LadderEntry {
    lat: f64,
    lon: f64,
    levels: Vec<u16>,
}

impl RTreeObject for LadderEntry {
    type Envelope = AABB<[f64; 2]>;
    fn envelope(&self) -> Self::Envelope {
        AABB::from_point([self.lon, self.lat])
    }
}

impl PointDistance for LadderEntry {
    fn distance_2(&self, point: &[f64; 2]) -> f64 {
        let dx = self.lon - point[0];
        let dy = self.lat - point[1];
        dx * dx + dy * dy
    }
}

/// Fast R-tree nearest-neighbour ladder lookup backed by stock `POINT027.DAT`.
pub struct SpatialLadder {
    tree: RTree<LadderEntry>,
}

impl SpatialLadder {
    pub fn from_stock_point(raw: &[u8]) -> Result<Self> {
        let recw = u16be(raw, 0x101A) as usize;
        if recw == 0 {
            bail!("not an X08-03 (QY8) POINT file (recw at 0x101a is 0)");
        }
        let rec_off = unaddr(u32be(raw, 0x1012));
        let nrec = (u32be(raw, 0x1016) as usize) / recw;
        let rec_end = rec_off + nrec * 40; // point_io.REC = 40
        let df_len = 0x200usize;
        let nb = (rec_end + df_len + ALIGN - 1) / ALIGN * ALIGN;
        let df = &raw[nb - df_len..nb];
        let name_tail = unaddr(u32be(df, 0x14C));
        let name_recs = read_frame_blocks(raw, nb, name_tail)?;
        let mut entries = Vec::with_capacity(name_recs.len());
        for nr in &name_recs {
            if nr.len() < 28 {
                continue;
            }
            let lat_w = u16be(nr, 2);
            let lon_w = u16be(nr, 4);
            let xw = u16be(nr, 6);
            let y = u16be(nr, 8);
            let items_o = if nr[10] >= 2 {
                16 + 4 * (((nr[10] as usize) * 2 - 4) / 4)
            } else {
                12
            };
            if items_o >= nr.len() {
                continue;
            }
            let o = items_o + nr[11] as usize * 2 + 4;
            if o + 8 > nr.len() {
                continue;
            }
            let nlevel = nr[o] as usize;
            let lv_o = o + 8;
            if lv_o + 2 * nlevel > nr.len() || nlevel == 0 {
                continue;
            }
            let mut levels = Vec::with_capacity(nlevel);
            for i in 0..nlevel {
                levels.push(u16be(nr, lv_o + 2 * i));
            }
            let (lat, lon) = parcel_latlon(lat_w, lon_w, xw & 0x7FF, y);
            entries.push(LadderEntry { lat, lon, levels });
        }
        Ok(Self {
            tree: RTree::bulk_load(entries),
        })
    }

    pub fn nearest(&self, lat: f64, lon: f64) -> Vec<u16> {
        self.tree
            .nearest_neighbor(&[lon, lat])
            .map(|e| e.levels.clone())
            .unwrap_or_else(|| vec![26, 10, 6, 35])
    }

    #[cfg(test)]
    pub fn from_pts(pts: Vec<(f64, f64, Vec<u16>)>) -> Self {
        let entries = pts
            .into_iter()
            .map(|(lat, lon, levels)| LadderEntry { lat, lon, levels })
            .collect();
        Self {
            tree: RTree::bulk_load(entries),
        }
    }
}

pub fn parse_bbox(s: &str) -> Result<(f64, f64, f64, f64)> {
    let parts: Vec<f64> = s
        .split(',')
        .map(|p| p.trim().parse::<f64>().context("invalid bbox float"))
        .collect::<Result<Vec<_>>>()?;
    if parts.len() != 4 {
        bail!("bbox must have 4 comma-separated floats: lon0,lat0,lon1,lat1");
    }
    Ok((parts[0], parts[1], parts[2], parts[3]))
}

// ---------------------------------------------------------------------------
// Pure-Rust WKB Polygon / MultiPolygon point-in-polygon boundary filter
// ---------------------------------------------------------------------------

const RING_BANDS: usize = 256;

#[derive(Clone)]
struct IndexedRing {
    y_min: f64,
    y_max: f64,
    inv_dy: f64,
    /// Pre-bucketed non-horizontal edges `(xi, yi, xj, yj)` indexed by Y band.
    bands: Vec<Vec<(f64, f64, f64, f64)>>,
}

impl IndexedRing {
    fn from_pts(ring: &[(f64, f64)]) -> Self {
        let n = ring.len();
        if n < 3 {
            return Self {
                y_min: 0.0,
                y_max: -1.0,
                inv_dy: 0.0,
                bands: Vec::new(),
            };
        }
        let mut y_min = f64::INFINITY;
        let mut y_max = f64::NEG_INFINITY;
        for &(_, y) in ring {
            if y < y_min {
                y_min = y;
            }
            if y > y_max {
                y_max = y;
            }
        }
        let dy = y_max - y_min;
        if dy <= 0.0 {
            return Self {
                y_min,
                y_max,
                inv_dy: 0.0,
                bands: Vec::new(),
            };
        }
        let nb = if n <= 32 { 1 } else { RING_BANDS };
        let inv_dy = (nb as f64) / dy;
        let mut bands = vec![Vec::new(); nb];
        let mut j = n - 1;
        for i in 0..n {
            let (xi, yi) = ring[i];
            let (xj, yj) = ring[j];
            if yi != yj {
                let (lo, hi) = if yi < yj { (yi, yj) } else { (yj, yi) };
                let b0 = (((lo - y_min) * inv_dy).floor() as isize).clamp(0, (nb - 1) as isize) as usize;
                let b1 = (((hi - y_min) * inv_dy).floor() as isize).clamp(0, (nb - 1) as isize) as usize;
                let edge = (xi, yi, xj, yj);
                for b in &mut bands[b0..=b1] {
                    b.push(edge);
                }
            }
            j = i;
        }
        Self {
            y_min,
            y_max,
            inv_dy,
            bands,
        }
    }

    #[inline]
    fn contains(&self, x: f64, y: f64) -> bool {
        if self.bands.is_empty() || y < self.y_min || y > self.y_max {
            return false;
        }
        let nb = self.bands.len();
        let bi = if nb == 1 {
            0
        } else {
            (((y - self.y_min) * self.inv_dy).floor() as isize).clamp(0, (nb - 1) as isize) as usize
        };
        let mut inside = false;
        for &(xi, yi, xj, yj) in &self.bands[bi] {
            if ((yi > y) != (yj > y)) && (x < (xj - xi) * (y - yi) / (yj - yi) + xi) {
                inside = !inside;
            }
        }
        inside
    }
}

#[derive(Clone)]
struct WkbPoly {
    bbox: (f64, f64, f64, f64),
    rings: Vec<IndexedRing>, // ring 0 = exterior, 1.. = holes
}

#[derive(Clone)]
pub struct Boundary {
    bbox: (f64, f64, f64, f64),
    polys: Vec<WkbPoly>,
}

#[cfg(test)]
fn ring_contains_brute(ring: &[(f64, f64)], x: f64, y: f64) -> bool {
    let mut inside = false;
    let n = ring.len();
    if n < 3 {
        return false;
    }
    let mut j = n - 1;
    for i in 0..n {
        let (xi, yi) = ring[i];
        let (xj, yj) = ring[j];
        if ((yi > y) != (yj > y)) && (x < (xj - xi) * (y - yi) / (yj - yi) + xi) {
            inside = !inside;
        }
        j = i;
    }
    inside
}

impl Boundary {
    pub fn from_wkb_file(path: &std::path::Path) -> Result<Self> {
        let data = std::fs::read(path).with_context(|| format!("reading WKB {:?}", path))?;
        Self::from_wkb(&data)
    }

    pub fn from_wkb(data: &[u8]) -> Result<Self> {
        fn parse_geom(data: &[u8], pos: &mut usize, polys: &mut Vec<WkbPoly>) -> Result<()> {
            if *pos + 5 > data.len() {
                bail!("truncated WKB geometry header");
            }
            let le = data[*pos] != 0;
            *pos += 1;
            let read_u32 = |d: &[u8], p: &mut usize| -> Result<u32> {
                if *p + 4 > d.len() {
                    bail!("truncated WKB u32");
                }
                let v = if le { u32le(d, *p) } else { u32be(d, *p) };
                *p += 4;
                Ok(v)
            };
            let read_f64 = |d: &[u8], p: &mut usize| -> Result<f64> {
                if *p + 8 > d.len() {
                    bail!("truncated WKB f64");
                }
                let v = if le { f64le(d, *p) } else { f64be(d, *p) };
                *p += 8;
                Ok(v)
            };
            let raw_type = read_u32(data, pos)?;
            let gtype = raw_type & 0xFF;
            let has_srid = (raw_type & 0x2000_0000) != 0;
            let has_z = (raw_type & 0x8000_0000) != 0 || ((raw_type / 1000) % 2 == 1);
            let has_m = (raw_type & 0x4000_0000) != 0 || ((raw_type / 1000) >= 2);
            if has_srid {
                let _ = read_u32(data, pos)?;
            }
            match gtype {
                3 => {
                    let n_rings = read_u32(data, pos)? as usize;
                    let mut rings = Vec::with_capacity(n_rings);
                    let (mut x0, mut y0, mut x1, mut y1) =
                        (f64::INFINITY, f64::INFINITY, f64::NEG_INFINITY, f64::NEG_INFINITY);
                    for ri in 0..n_rings {
                        let n_pts = read_u32(data, pos)? as usize;
                        let mut ring = Vec::with_capacity(n_pts);
                        for _ in 0..n_pts {
                            let x = read_f64(data, pos)?;
                            let y = read_f64(data, pos)?;
                            if has_z {
                                let _ = read_f64(data, pos)?;
                            }
                            if has_m {
                                let _ = read_f64(data, pos)?;
                            }
                            if ri == 0 {
                                x0 = x0.min(x);
                                y0 = y0.min(y);
                                x1 = x1.max(x);
                                y1 = y1.max(y);
                            }
                            ring.push((x, y));
                        }
                        rings.push(IndexedRing::from_pts(&ring));
                    }
                    polys.push(WkbPoly {
                        bbox: (x0, y0, x1, y1),
                        rings,
                    });
                }
                6 | 7 => {
                    let n_geoms = read_u32(data, pos)? as usize;
                    for _ in 0..n_geoms {
                        parse_geom(data, pos, polys)?;
                    }
                }
                other => bail!("unsupported WKB geometry type {}", other),
            }
            Ok(())
        }

        let mut pos = 0usize;
        let mut polys = Vec::new();
        parse_geom(data, &mut pos, &mut polys)?;
        if polys.is_empty() {
            bail!("WKB contains no polygons");
        }
        let mut bb = polys[0].bbox;
        for p in &polys[1..] {
            bb.0 = bb.0.min(p.bbox.0);
            bb.1 = bb.1.min(p.bbox.1);
            bb.2 = bb.2.max(p.bbox.2);
            bb.3 = bb.3.max(p.bbox.3);
        }
        Ok(Self { bbox: bb, polys })
    }

    #[inline]
    pub fn contains(&self, lon: f64, lat: f64) -> bool {
        if lon < self.bbox.0 || lon > self.bbox.2 || lat < self.bbox.1 || lat > self.bbox.3 {
            return false;
        }
        for p in &self.polys {
            if lon < p.bbox.0 || lon > p.bbox.2 || lat < p.bbox.1 || lat > p.bbox.3 {
                continue;
            }
            if !p.rings.is_empty() && p.rings[0].contains(lon, lat) {
                let in_hole = p.rings[1..].iter().any(|h| h.contains(lon, lat));
                if !in_hole {
                    return true;
                }
            }
        }
        false
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_parcel_exact_lisbon_and_reykjavik() {
        let (lw, lo_w, x, y) = parcel_point(38.7223, -9.1393);
        assert_eq!((lw, lo_w), (0x9D0E, 0xC96F));
        let (la2, lo2) = parcel_latlon(lw, lo_w, x, y);
        assert!((la2 - 38.7223).abs() < 1e-4);
        assert!((lo2 - (-9.1393)).abs() < 1e-4);
        assert_eq!(code_rc(lw, lo_w).map(|(r, c)| parcel_code_l1(r, c)), Some((lw, lo_w)));

        let (rlw, rlo, _, _) = parcel_point(64.1466, -21.9426);
        assert_eq!((rlw, rlo), (0xB01F, 0xC30D));
    }

    #[test]
    fn test_addr_and_cmp_roundtrip() {
        for off in [0usize, 0x100, 0x700, 0x800, 0x1100, 0x12300] {
            assert_eq!(unaddr(addr(off).unwrap()), off);
        }
        let sample: Vec<u8> = (0..200_000).map(|i| (i * 37 % 251) as u8).collect();
        let (c, i) = wrap_cmp(&sample);
        assert_eq!(unwrap_cmp(&c, &i).unwrap(), sample);
    }

    #[test]
    fn test_trie_roundtrip() {
        let keys = vec![
            (b"A1".to_vec(), 0, 1),
            (b"A10".to_vec(), 1, 2),
            (b"IC19".to_vec(), 3, 1),
        ];
        let (blob, _first) = build_trie(&keys, 12, 1, 9);
        assert_eq!(walk_trie(&blob, 0, 12, 1, 9), keys);
    }

    #[test]
    fn test_zlib_w13_header_and_roundtrip() {
        let mut data = Vec::with_capacity(4096);
        for i in 0..2048u32 {
            data.extend_from_slice(&((i % 97) as u16).to_be_bytes());
        }
        let z = zlib_compress_w13(&data);
        assert_eq!(z[0], 0x58);
        assert_eq!(z[1], 0x85);
        assert_eq!(z.len() % 2, 0);
        let z15 = zlib_compress_w15_pad4(b"CLARION QY7 X08-02 TEST PAYLOAD " .repeat(8).as_slice());
        assert_eq!(z15[0], 0x78);
        assert_eq!(z15.len() % 4, 0);
        assert_eq!(
            zlib_decompress(&z15).unwrap(),
            b"CLARION QY7 X08-02 TEST PAYLOAD ".repeat(8)
        );
        assert_eq!(z.len() % 2, 0);
        let back = zlib_decompress(&z).unwrap();
        assert_eq!(back, data);
    }

    #[test]
    fn test_indexed_ring_matches_bruteforce() {
        // Polygon with > 32 vertices (circle) and a square hole
        let mut outer = Vec::new();
        for i in 0..64 {
            let a = (i as f64) * std::f64::consts::TAU / 64.0;
            outer.push((a.cos() * 10.0, a.sin() * 10.0));
        }
        outer.push(outer[0]);
        let hole = vec![(-2.0, -2.0), (2.0, -2.0), (2.0, 2.0), (-2.0, 2.0), (-2.0, -2.0)];
        let idx_outer = IndexedRing::from_pts(&outer);
        let idx_hole = IndexedRing::from_pts(&hole);
        for iy in -12..=12 {
            for ix in -12..=12 {
                let x = ix as f64 + 0.13;
                let y = iy as f64 + 0.27;
                assert_eq!(idx_outer.contains(x, y), ring_contains_brute(&outer, x, y));
                assert_eq!(idx_hole.contains(x, y), ring_contains_brute(&hole, x, y));
            }
        }
    }
}
