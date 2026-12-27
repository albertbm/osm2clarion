// SPDX-License-Identifier: GPL-3.0-or-later
//! Native QY8 REFER001/ZCODE*.DAT (multi-record postcode merge) builder.

use crate::clarion::{
    addr, build_trie, pad_align, put_u16be, put_u32be, u16be, u32be, unaddr, unwrap_cmp,
    walk_trie, wrap_cmp, SpatialLadder, ALIGN,
};
use anyhow::{bail, Context, Result};
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::Path;

pub const ZCODE_CR: usize = 12;
pub const ZCODE_KW: usize = 1;
pub const ZCODE_REC: usize = 16;
pub const ZCODE_REC_W: usize = 8;
pub const ZCODE_TRIE_AT: usize = 0x1100;

pub type ZcodeMap = BTreeMap<Vec<u8>, Vec<Vec<u16>>>;

pub fn norm_postcode(raw: &str) -> Vec<String> {
    let digits: String = raw.chars().filter(|c| c.is_ascii_digit()).collect();
    if digits.len() == 7 {
        vec![digits[..4].to_string(), digits]
    } else if digits.len() == 4 {
        vec![digits]
    } else {
        Vec::new()
    }
}

pub const ZCODE_HDR_START: usize = 0x1000;
pub const ZCODE_HDR_END: usize = 0x1800;

/// Locate the active ZCODE frame header offset (`0x1000` for QY8 / QY7 Form A,
/// or `0x1100`+ for QY7 Form B which opens with a stub at `0x1000`).
/// Matches `osm2clarion/tools/zcode_io.py:records_at`.
pub fn find_zcode_header(raw: &[u8]) -> Result<usize> {
    let mut h = ZCODE_HDR_START;
    while h + 0x40 <= raw.len() && h < ZCODE_HDR_END {
        let node_w = u32be(raw, h + 6);
        let rec_addr = u32be(raw, h + 0x12);
        if node_w != 0 && node_w != 0xFFFF_FFFF && rec_addr != 0xFFFF_FFFF {
            let off = unaddr(rec_addr);
            let n = (u32be(raw, h + 0x16) as usize) / ZCODE_REC_W;
            if off + n * ZCODE_REC <= raw.len() {
                return Ok(h);
            }
        }
        h += ALIGN;
    }
    bail!("no active ZCODE frame header found in 0x1000..0x1800")
}

/// Walk a QY7 Form B ZCODE table (12-byte entries starting at `hdr_off + 0x104`).
/// Entry layout (docs/REFER-FILES.md): `u16 size, u16 0, u8 tag, u8 0, u16 count, u32 offset`.
/// When `count > 0`, `target = base + offset * 2` points at `count` 16-byte records.
/// When `count == 0`, `target` points at a child table ending in `size == 0` (or `tag == 0xFF`).
fn walk_zcode_form_b_table(
    raw: &[u8],
    base: usize,
    node_off: usize,
    prefix: &mut Vec<u8>,
    rec_base: usize,
    out: &mut ZcodeMap,
    depth: usize,
) {
    if depth > 16 {
        return;
    }
    let mut p = node_off;
    while p + 12 <= raw.len() {
        let size = u16be(raw, p);
        let tag = raw[p + 4];
        let count = u16be(raw, p + 6) as usize;
        let off_w = u32be(raw, p + 8) as usize;
        p += 12;
        if size == 0 || tag == 0xFF {
            break;
        }
        let target = base + off_w * 2;
        prefix.push(tag);
        if count > 0 {
            let mut lads = Vec::with_capacity(count);
            for j in 0..count {
                let o = rec_base + off_w * 2 + j * ZCODE_REC;
                if o + ZCODE_REC > raw.len() {
                    break;
                }
                let mut lv = Vec::with_capacity(7);
                for w in 0..7 {
                    let v = u16be(raw, o + 2 * w);
                    if v == 0xFFFF {
                        break;
                    }
                    lv.push(v);
                }
                lads.push(lv);
            }
            if !lads.is_empty() {
                out.insert(prefix.clone(), lads);
            }
        } else if target > node_off && target + 12 <= raw.len() {
            walk_zcode_form_b_table(raw, base, target, prefix, rec_base, out, depth + 1);
        }
        prefix.pop();
    }
}

pub fn read_zcode_map(raw: &[u8]) -> Result<(Vec<u8>, ZcodeMap)> {
    let hdr_off = find_zcode_header(raw)?;
    let trie_at = hdr_off + 0x100;
    let off = unaddr(u32be(raw, hdr_off + 0x12));
    if hdr_off > ZCODE_HDR_START {
        // QY7 Form B: stub at 0x1000, real header at hdr_off (e.g. 0x1100).
        // Try Form A trie first if the header looks like a Form A trie; else Form B table at hdr_off + 0x104.
        let mut mapping = ZcodeMap::new();
        let table_at = hdr_off + 0x104;
        if table_at + 12 <= raw.len() {
            let mut pfx = Vec::new();
            walk_zcode_form_b_table(raw, table_at, table_at, &mut pfx, off, &mut mapping, 0);
        }
        if mapping.is_empty() && trie_at + ZCODE_CR <= raw.len() {
            for (k, idx, cnt) in walk_trie(raw, trie_at, ZCODE_CR, ZCODE_KW, ZCODE_REC_W) {
                let mut lads = Vec::with_capacity(cnt);
                for j in 0..cnt {
                    let o = off + (idx + j) * ZCODE_REC;
                    if o + ZCODE_REC > raw.len() {
                        break;
                    }
                    let mut lv = Vec::with_capacity(7);
                    for w in 0..7 {
                        let v = u16be(raw, o + 2 * w);
                        if v == 0xFFFF {
                            break;
                        }
                        lv.push(v);
                    }
                    lads.push(lv);
                }
                mapping.insert(k, lads);
            }
        }
        return Ok((raw[..trie_at].to_vec(), mapping));
    }
    let keys = walk_trie(raw, trie_at, ZCODE_CR, ZCODE_KW, ZCODE_REC_W);
    let mut mapping = ZcodeMap::new();
    for (k, idx, cnt) in keys {
        let mut lads = Vec::with_capacity(cnt);
        for j in 0..cnt {
            let o = off + (idx + j) * ZCODE_REC;
            let mut lv = Vec::with_capacity(7);
            for w in 0..7 {
                let v = u16be(raw, o + 2 * w);
                if v == 0xFFFF {
                    break;
                }
                lv.push(v);
            }
            lads.push(lv);
        }
        mapping.insert(k, lads);
    }
    Ok((raw[..trie_at].to_vec(), mapping))
}

pub fn assemble_zcode_map(prefix: &[u8], mapping: &ZcodeMap) -> Result<Vec<u8>> {
    let hdr_off = if prefix.len() >= ZCODE_HDR_START + 0x200 {
        prefix.len() - 0x100
    } else {
        ZCODE_HDR_START
    };
    assemble_zcode_map_at(prefix, mapping, hdr_off)
}

pub fn assemble_zcode_map_at(prefix: &[u8], mapping: &ZcodeMap, hdr_off: usize) -> Result<Vec<u8>> {
    let mut keys: Vec<(Vec<u8>, usize, usize)> = Vec::with_capacity(mapping.len());
    let mut recs: Vec<u8> = Vec::with_capacity(mapping.len() * ZCODE_REC);

    for (k, raw_lads) in mapping {
        let unique: BTreeSet<&Vec<u16>> = raw_lads.iter().collect();
        if unique.is_empty() {
            continue;
        }
        keys.push((k.clone(), recs.len() / ZCODE_REC, unique.len()));
        for lv in unique {
            let mut rec = [0xFFu8; ZCODE_REC];
            for (i, &w) in lv.iter().take(7).enumerate() {
                put_u16be(&mut rec, 2 * i, w);
            }
            rec[ZCODE_REC - 2] = 0;
            rec[ZCODE_REC - 1] = 0;
            recs.extend_from_slice(&rec);
        }
    }

    let (node, first) = build_trie(&keys, ZCODE_CR, ZCODE_KW, ZCODE_REC_W);
    let mut out = Vec::with_capacity(prefix.len() + node.len() + recs.len() + 2 * ALIGN);
    out.extend_from_slice(prefix);
    out[hdr_off + 0x32] = (ZCODE_CR / 2) as u8;
    out[hdr_off + 0x33] = ZCODE_KW as u8;
    put_u32be(&mut out, hdr_off + 0x06, (node.len() / 2) as u32);
    put_u16be(&mut out, hdr_off + 0x0E, first);
    put_u32be(&mut out, hdr_off + 0x16, ((recs.len() / ZCODE_REC) * ZCODE_REC_W) as u32);
    put_u16be(&mut out, hdr_off + 0x1A, ZCODE_REC_W as u16);
    out.extend_from_slice(&node);
    pad_align(&mut out, ALIGN);
    let recs_off = out.len();
    put_u32be(&mut out, hdr_off + 0x12, addr(recs_off)?);
    out.extend_from_slice(&recs);
    pad_align(&mut out, ALIGN);
    Ok(out)
}

pub fn cmd_zcode_check(stock_cmp: &Path, stock_ind: &Path) -> Result<()> {
    let cmp_b = fs::read(stock_cmp).with_context(|| format!("reading {:?}", stock_cmp))?;
    let ind_b = fs::read(stock_ind).with_context(|| format!("reading {:?}", stock_ind))?;
    let raw = unwrap_cmp(&cmp_b, &ind_b)?;
    let (prefix, mapping) = read_zcode_map(&raw)?;
    let n_recs: usize = mapping.values().map(|v| v.len()).sum();
    let rebuilt = assemble_zcode_map(&prefix, &mapping)?;
    let (_, m2) = read_zcode_map(&rebuilt)?;
    let mut norm_orig = ZcodeMap::new();
    for (k, v) in &mapping {
        let mut s = v.clone();
        s.sort();
        s.dedup();
        norm_orig.insert(k.clone(), s);
    }
    if m2 != norm_orig {
        bail!("ZCODE round-trip map mismatch");
    }
    println!(
        "ZCODE ROUNDTRIP OK: keys={} recs={} plain={} B (stock={} B)",
        mapping.len(),
        n_recs,
        rebuilt.len(),
        raw.len()
    );
    Ok(())
}

pub fn build_zcode_merge(
    stock_cmp_b: &[u8],
    stock_ind_b: &[u8],
    ladders: &SpatialLadder,
    found: &BTreeMap<String, (f64, f64)>,
    country_num: u16,
    out_dir: &Path,
) -> Result<(usize, usize, usize, usize, usize, usize)> {
    let raw = unwrap_cmp(stock_cmp_b, stock_ind_b)?;
    let (prefix, mut mapping) = read_zcode_map(&raw)?;
    let orig_keys = mapping.len();
    let orig_recs: usize = mapping.values().map(|v| v.len()).sum();

    let mut added_keys = 0usize;
    for (code, &(la, lo)) in found {
        let kb = code.as_bytes().to_vec();
        if !mapping.contains_key(&kb) {
            let mut lv = ladders.nearest(la, lo);
            lv.truncate(4);
            mapping.insert(kb, vec![lv]);
            added_keys += 1;
        }
    }

    let out_plain = assemble_zcode_map(&prefix, &mapping)?;
    let (_, m2) = read_zcode_map(&out_plain)?;
    if m2.len() != mapping.len() {
        bail!("ZCODE readback key mismatch: {} != {}", m2.len(), mapping.len());
    }
    let total_recs: usize = m2.values().map(|v| v.len()).sum();
    let (cmp_b, ind_b) = wrap_cmp(&out_plain);
    let out_r1 = out_dir.join("REFER001");
    fs::create_dir_all(&out_r1)?;
    fs::write(out_r1.join(format!("ZCODE{:03}.DAT.cmp", country_num)), &cmp_b)?;
    fs::write(out_r1.join(format!("ZCODE{:03}.DAT.ind", country_num)), &ind_b)?;
    Ok((orig_keys, orig_recs, added_keys, m2.len(), total_recs, cmp_b.len()))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_zcode_roundtrip_and_norm() {
        assert_eq!(norm_postcode("1000-001"), vec!["1000", "1000001"]);
        assert_eq!(norm_postcode("4000"), vec!["4000"]);
        let pfx = vec![0u8; ZCODE_TRIE_AT];
        let mut map = ZcodeMap::new();
        map.insert(b"1000".to_vec(), vec![vec![26, 10, 6, 35], vec![26, 10, 6, 36]]);
        map.insert(b"1000001".to_vec(), vec![vec![26, 10, 6, 35]]);
        map.insert(b"4000".to_vec(), vec![vec![26, 13, 12, 1]]);
        let bin = assemble_zcode_map(&pfx, &map).unwrap();
        let (_, back) = read_zcode_map(&bin).unwrap();
        assert_eq!(back, map);
    }

    #[test]
    fn test_zcode_form_b_stub_at_0x1000_header_at_0x1100() {
        // Synthetic QY7 Form B: stub at 0x1000 (node_w=0, rec_addr=0xffffffff),
        // real header at 0x1100, trie/table at 0x1200.
        let mut pfx = vec![0u8; 0x1200];
        put_u32be(&mut pfx, 0x1006, 0);
        put_u32be(&mut pfx, 0x1012, 0xFFFF_FFFF);
        let mut map = ZcodeMap::new();
        map.insert(b"4700".to_vec(), vec![vec![26, 3, 1]]);
        let bin = assemble_zcode_map_at(&pfx, &map, 0x1100).unwrap();
        assert_eq!(find_zcode_header(&bin).unwrap(), 0x1100);
        assert_eq!(u32be(&bin, 0x1012), 0xFFFF_FFFF);
        let (p2, back) = read_zcode_map(&bin).unwrap();
        assert_eq!(p2.len(), 0x1200);
        assert_eq!(back, map);
    }
}
